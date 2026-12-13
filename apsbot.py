import feedparser
import requests
import time
import os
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

    # Phase 1: generate every summary first. If any LLM call fails, the exception
    # propagates before anything is posted, and the caller does not save the date,
    # so a rerun after the outage picks up the same entries without duplicates.
    messages_to_post = []
    for info in reversed(extracted_info):
        if info['content'].strip() in MISSING_TEXT and info['summary'].strip() in MISSING_TEXT:
            # The publisher provided no abstract: post 要約なし without calling the LLM.
            translated_summary = NO_ABSTRACT
        else:
            content_message = f"Content: {info['content']}\nSuppl: {info['summary']}"
            translated_summary = generate_summary(system_instruction, content_message)
        print(translated_summary)
        messages_to_post.append((info, format_to_markdown(info, translated_summary)))

    # Phase 2: post to Discord.
    for info, markdown_message in messages_to_post:
        # ここでDiscordにメッセージをPOSTする
        payload = {"content": markdown_message}
        
        # 本番では以下のコメントアウトを外す
        for url in webhook_urls:
            response = requests.post(url, json=payload)
            if response.status_code in (200, 204):
                print(f"Successfully posted to Discord: {info['title']}")
            else:
                print(f"Failed to post to Discord: {info['title']} ({response.status_code})")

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
        print(f"Error: LLM generation failed ({describe_llm_error(e)}). Nothing was posted and the date was not saved.")
        sys.exit(1)
    save_latest_entry_date(latest_entry_date)
else:
    print("No new entries, no action required.")
