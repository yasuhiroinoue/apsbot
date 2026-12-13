import feedparser
import requests
import time
import os
import hashlib
import json
from datetime import datetime
from dateutil.relativedelta import relativedelta
from datetime import datetime, timezone


from dotenv import load_dotenv

import sys

from openai import OpenAI, OpenAIError

# Load environment variables
load_dotenv()

# Configuration loads from .env
webhook_urls = os.environ.get("WEBHOOK_URLS").split(",")

date_file_path = os.getenv("DATE_FILE_PATH")  # Changed from HASH_FILE_PATH
rss_url = os.getenv("RSS_URL")

# LLM: any model served behind an OpenAI-compatible endpoint (e.g. the lab's LiteLLM proxy).
# Switching between GPT / Claude / Gemini only needs a different LLM_MODEL.
LLM_BASE_URL = (os.getenv("LLM_BASE_URL") or "").strip()
LLM_API_KEY = (os.getenv("LLM_API_KEY") or "").strip()
LLM_MODEL = (os.getenv("LLM_MODEL") or "").strip()
LLM_TIMEOUT_SECONDS = 120
LLM_MAX_RETRIES = 2

# Stop before doing anything if the LLM settings are incomplete (values are never printed).
_missing_settings = [
    name
    for name, value in (("LLM_BASE_URL", LLM_BASE_URL), ("LLM_API_KEY", LLM_API_KEY), ("LLM_MODEL", LLM_MODEL))
    if not value
]
if _missing_settings:
    print(f"Error: required settings are missing or empty: {', '.join(_missing_settings)}")
    sys.exit(1)
if not LLM_BASE_URL.startswith(("http://", "https://")):
    print("Error: LLM_BASE_URL must start with http:// or https://")
    sys.exit(1)

client = OpenAI(
    base_url=LLM_BASE_URL,
    api_key=LLM_API_KEY,
    timeout=LLM_TIMEOUT_SECONDS,
    max_retries=LLM_MAX_RETRIES,
)

# Posted when the publisher provides no abstract at all (not an LLM failure).
NO_ABSTRACT = "要約なし"
MISSING_TEXT = {"", "No content available", "No summary available"}


class GenerationError(Exception):
    """The LLM call finished but returned no usable text."""


def generate_summary(system_instruction, user_message):
    """Return the model's non-empty reply, or raise (OpenAIError / GenerationError)."""
    response = client.chat.completions.create(
        model=LLM_MODEL,
        messages=[
            {"role": "system", "content": system_instruction},
            {"role": "user", "content": user_message},
        ],
    )
    if not response.choices:
        raise GenerationError("the response has no choices")
    choice = response.choices[0]
    text = choice.message.content
    if not isinstance(text, str) or not text.strip():
        raise GenerationError(f"the response is empty (finish_reason={choice.finish_reason})")
    return text.strip()


def describe_llm_error(error):
    """Short description of an LLM failure for the log, with the API key masked."""
    status = getattr(error, "status_code", None)
    message = " ".join(str(error).replace(LLM_API_KEY, "***").split())[:300]
    return type(error).__name__ + (f" (HTTP {status})" if status else "") + f": {message}"


# ---- Discord posting (issue #2) ----
DISCORD_TIMEOUT_SECONDS = 15
DISCORD_MAX_ATTEMPTS = 5
DISCORD_MAX_RETRY_AFTER_SECONDS = 60


class PostError(Exception):
    """A Discord post failed: a permanent error (4xx other than 429), or retries ran out."""


def _retry_after_seconds(response):
    value = response.headers.get("Retry-After")
    if value is None:
        try:
            value = response.json().get("retry_after")
        except (ValueError, AttributeError):
            value = None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        seconds = 1.0
    return min(max(seconds, 0.0), DISCORD_MAX_RETRY_AFTER_SECONDS)


def post_to_discord(url, payload):
    """Post one message. Returns on 200/204. Retries 429 (after Retry-After), 5xx and
    network errors, up to DISCORD_MAX_ATTEMPTS attempts in total; any other status
    (including 3xx) fails at once. Raises PostError on failure.
    The webhook URL is never printed (it contains the webhook token)."""
    for attempt in range(1, DISCORD_MAX_ATTEMPTS + 1):
        try:
            # No redirects: a 200 from some other page must not count as a post.
            response = requests.post(url, json=payload, timeout=DISCORD_TIMEOUT_SECONDS, allow_redirects=False)
        except requests.RequestException as e:
            problem, wait = type(e).__name__, 2 ** (attempt - 1)
        else:
            if response.status_code in (200, 204):
                return
            if response.status_code == 429:
                problem, wait = "HTTP 429", _retry_after_seconds(response)
            elif response.status_code >= 500:
                problem, wait = f"HTTP {response.status_code}", 2 ** (attempt - 1)
            else:
                raise PostError(f"HTTP {response.status_code}")  # status only: the reason text comes from the server
        if attempt == DISCORD_MAX_ATTEMPTS:
            raise PostError(f"{problem}, gave up after {DISCORD_MAX_ATTEMPTS} attempts")
        print(f"Discord post failed ({problem}); retrying in {wait:g} s ({attempt}/{DISCORD_MAX_ATTEMPTS})")
        time.sleep(wait)


# Record of (webhook, article) pairs already posted in an unfinished run, so a rerun after a
# failed post continues where it stopped instead of posting the same articles again.
# It lives next to the state file and is deleted once the state file has been saved.
def posted_record_path(state_path):
    return state_path + ".posted.json"


def webhook_id(url):
    """Short, non-secret identifier of a webhook (the URL itself contains its token)."""
    return hashlib.sha256(url.strip().encode()).hexdigest()[:12]


def load_posted(path):
    """Pairs already posted. A missing file means none; an unreadable one stops the run
    (keeping the file), since treating it as empty would post everything again."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return set()
    except ValueError:
        data = None
    posted = data.get("posted") if isinstance(data, dict) else None
    if not isinstance(posted, list) or not all(isinstance(x, str) for x in posted):
        raise PostError(f"cannot read the posted record {os.path.basename(path)}; check it, or delete it to post everything again")
    return set(posted)


def article_key(link, title):
    """Identify an article in the posted record: its link, or its title if it has no real link."""
    link = (link or "").strip()
    return link if link.startswith(("http://", "https://")) else "title:" + (title or "")


def save_posted(path, posted):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"posted": sorted(posted)}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def remove_posted_record(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def get_latest_entry_date(rss_data):
    # print(rss_data)
    if not rss_data['entries']:
        print("No entries found in the RSS feed.")
        return None
    for entry in rss_data['entries']:
        # publication_date = entry.get('dc:date')  # Adjusting to fetch 'dc:date'
        publication_date = entry.get('prism_publicationdate', 'No publication date available')
        # print(entry)
        # print(publication_date)
        if publication_date:
            # Assuming the date is in ISO 8601 format
            return datetime.fromisoformat(publication_date.replace('Z', '+00:00'))
    print("No valid publication date found in the entries.")
    return None

def save_latest_entry_date(pub_date):
    with open(date_file_path, 'w') as file:
        # ISO format with timezone
        file.write(pub_date.isoformat())


def read_latest_entry_date():
    if not os.path.exists(date_file_path):
        # Return a timezone-aware datetime object 8days before the current time
        return datetime.now(timezone.utc) - relativedelta(days=8)
    with open(date_file_path, 'r') as file:
        date_str = file.read().strip()  # Use .strip() to remove any leading/trailing whitespace
        # Ensure the datetime object is timezone-aware
        return datetime.fromisoformat(date_str)

def process_rss_feed(rss_data, last_processed_date):
    extracted_info = []
    for entry in rss_data['entries']:
        publication_date_str =  entry.get('prism_publicationdate', 'No publication date available')
        if publication_date_str:
            # Replace 'Z' with '+00:00' for compatibility and parse the ISO 8601 format
            try:
                publication_date = datetime.fromisoformat(publication_date_str.replace('Z', '+00:00'))
                # print(publication_date)
            except ValueError:
                print(f"Error parsing date: {publication_date_str}")
                continue
            
            
            if publication_date > last_processed_date:
                title = entry.get('title', 'No title available')
                author = entry.get('author', 'No author available')
                publication_date = entry.get('prism_publicationdate', 'No publication date available')
                doi = entry.get('prism_doi', 'No DOI available')
                link = entry.get('link', 'No link available')  # Link to the original article
                summary = entry.get('summary', 'No summary available').split('<br />')[0]
                content = entry.get('content', [{}])[0].get('value', 'No content available')

                extracted_info.append({
                    'title': title, 
                    'authors': author, 
                    'publication_date': publication_date, 
                    'doi': doi, 
                    'content': content, 
                    'summary': summary, 
                    'link': link
                })
    return extracted_info


def format_to_markdown(info, summary):
    # Format the extracted information into markdown
    markdown_format = (
        f"- **{info['title']}**\n"
        f" {info['authors']}\n"
        f" {info['publication_date']}\n"
        f" ```{summary}```\n"
        f" {info['link']}\n"
    )
    
    return markdown_format

def generate_and_send_messages(extracted_info, webhook_urls):
    system_instruction = """あなたは高度な英語-日本語翻訳者です。提供された英語の論文要旨を学術的な聴衆に向けて日本語に要約してください。要約は100文字以内に抑え、論文の核心を簡潔に表現してください。文字数の制限は論文の内容の複雑さによって柔軟に調整可能です。要約が不可能な場合、または「Abstract not found.」と入力された場合は、「要約なし」と返してください。論文要旨が短い場合、直接的な日本語訳を提供してください。プロセスの結果として、要約または翻訳されたテキストのみを返すようにしてください。"""

    posted_path = posted_record_path(date_file_path)
    posted = load_posted(posted_path)
    hooks = [(url.strip(), webhook_id(url)) for url in webhook_urls if url.strip()]
    if not hooks:
        raise PostError("no webhook URL is configured (WEBHOOK_URLS)")

    # Phase 1: generate every summary first. If any LLM call fails, the exception
    # propagates before anything is posted, and the caller does not save the date,
    # so a rerun after the outage picks up the same entries without duplicates.
    # Articles already posted to every webhook by an earlier, unfinished run are skipped.
    messages_to_post = []
    for info in reversed(extracted_info):
        key_of_article = article_key(info['link'], info['title'])
        if all(f"{hid}|{key_of_article}" in posted for _, hid in hooks):
            print(f"Already posted, skipping: {info['title']}")
            continue
        if info['content'].strip() in MISSING_TEXT and info['summary'].strip() in MISSING_TEXT:
            # The publisher provided no abstract: post 要約なし without calling the LLM.
            translated_summary = NO_ABSTRACT
        else:
            content_message = f"Content: {info['content']}\nSuppl: {info['summary']}"
            translated_summary = generate_summary(system_instruction, content_message)
        print(translated_summary)
        messages_to_post.append((info, key_of_article, format_to_markdown(info, translated_summary)))

    # Phase 2: post to Discord. Stop at the first post that fails (PostError); every
    # successful post is recorded first, so a rerun posts only what is left.
    for info, key_of_article, markdown_message in messages_to_post:
        payload = {"content": markdown_message}
        for url, hid in hooks:
            key = f"{hid}|{key_of_article}"
            if key in posted:
                continue
            post_to_discord(url, payload)
            posted.add(key)
            save_posted(posted_path, posted)
            print(f"Successfully posted to Discord: {info['title']}")

        time.sleep(1)  # Discord への連続投稿の間隔

# Main logic to check for updates in the RSS feed and process them
rss_feed_data = feedparser.parse(rss_url)
latest_entry_date = get_latest_entry_date(rss_feed_data)
last_processed_date = read_latest_entry_date()

if latest_entry_date and (not last_processed_date or latest_entry_date > last_processed_date):
    print("New entry found, processing...")
    extracted_info = process_rss_feed(rss_feed_data, last_processed_date)
    try:
        generate_and_send_messages(extracted_info, webhook_urls)
    except (OpenAIError, GenerationError) as e:
        print(f"Error: LLM generation failed ({describe_llm_error(e)}). Nothing was posted in this run and the date was not saved.")
        sys.exit(1)
    except PostError as e:
        print(f"Error: Discord posting stopped ({e}). The date was not saved; rerun to post the remaining articles.")
        sys.exit(1)
    save_latest_entry_date(latest_entry_date)
    remove_posted_record(posted_record_path(date_file_path))
else:
    print("No new entries, no action required.")
