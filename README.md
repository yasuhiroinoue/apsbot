
# APSBot: American Physical Society Feed Translator and Notifier

`apsbot.py` is a Python script designed to monitor updates from the American Physical Society's Physical Review Journals RSS feed (Editors' Suggestions), translate the new entries into Japanese (while keeping certain elements in English), and post the summaries to a Discord channel. This tool is invaluable for researchers, students, and enthusiasts looking to stay updated on the latest publications in the field of physics and share this knowledge within a community on Discord.

## Features

- Monitors the RSS feed from American Physical Society's Physical Review Journals for new publications (Editors' Suggestions).
- Translates the titles, summaries, and other key details of publications to Japanese, retaining the titles and authors in English.
- Posts the translated summaries to a specified Discord channel through a webhook.
- Uses environment variables to manage sensitive information like API keys and webhook URLs securely.

## Prerequisites

To use `apsbot.py`, you need:

- Python 3.9 or newer.
- An OpenAI-compatible chat completions endpoint and an API key for it — for example a [LiteLLM](https://github.com/BerriAI/litellm) proxy that serves GPT, Claude or Gemini models.
- A Discord channel and one or more webhook URLs for posting the updates.

## Setup

1. **Clone the Repository**

    Start by cloning the repository and navigating into the project directory:

    ```bash
    git clone https://github.com/yasuhiroinoue/apsbot.git
    cd apsbot
    ```

2. **Install Dependencies**

    Install the required Python libraries:

    ```bash
    pip install feedparser requests python-dotenv python-dateutil openai
    ```

    Tested on Python 3.12.3 with `openai` 3.59.0, `feedparser` 6.0.11, `requests` 2.32.3, `python-dotenv` 1.2.2 and `python-dateutil` 2.9.0.post0.

3. **Configure Environment Variables**

    Copy `env.example` to `.env` (`cp env.example .env`) and update it with your specific details:

    ```
    WEBHOOK_URLS=https://discord.com/api/webhooks/your_webhook_url1,https://discord.com/api/webhooks/your_webhook_url2
    LLM_BASE_URL=http://127.0.0.1:4000/v1
    LLM_API_KEY=your_api_key
    LLM_MODEL=gpt-6.2-sol
    DATE_FILE_PATH=path_to_store_last_processed_date.txt
    RSS_URL=http://feeds.aps.org/rss/allsuggestions.xml
    ```

    These settings include your Discord webhook URLs (comma-separated), the OpenAI-compatible endpoint, API key and model used for the summaries, and the path for a file to track the last processed date from the RSS feed. `LLM_BASE_URL`, `LLM_API_KEY` and `LLM_MODEL` are required; the script stops at start-up if any of them is missing.

    To use another model (GPT, Claude, Gemini, ...), change only `LLM_MODEL` to a name your endpoint serves.

4. **Running the Script**

    Run `apsbot.py` to start monitoring the RSS feed and posting updates:

    ```bash
    python apsbot.py
    ```

## Usage

With `apsbot.py`, you can ensure that you and your community are always informed about the latest research and articles published in the Physical Review Journals. The script can be set up to run periodically via a cron job or another task scheduler to automate the process of fetching, translating, and posting updates.

### Running periodically with cron

Open the user crontab:

```bash
crontab -e
```

Then add a line such as the following to run weekly on Sunday at 00:00:

```
0 0 * * 0 /path/to/venv/bin/python3 /path/to/apsbot/apsbot.py
```

Notes:

- Use absolute paths for both the Python interpreter and the script — cron does not inherit your shell `PATH`.
- `python-dotenv` loads `.env` from the script's working directory. If you invoke the script from elsewhere, either `cd` into the project first (`0 0 * * 0 cd /path/to/apsbot && /path/to/venv/bin/python3 apsbot.py`) or set `DATE_FILE_PATH` to an absolute path and place `.env` next to the script.
- If an entry has no abstract in the feed, `要約なし` is posted without calling the LLM.
- If the LLM call fails (endpoint down, timeout, error, or an empty reply), the script exits with status 1 **before posting anything** and does not save the date, so simply rerun it once the endpoint is back.
- Discord posting: each post gets up to 5 attempts in total. A 429 waits for the delay Discord asks for (at most 60 s); 5xx and network errors wait 1, 2, 4 and 8 s. Any other status (e.g. a redirect, 400, or 404 for a deleted webhook) stops at once. If a post still fails, the script stops there, exits with status 1 and does not save the date. Each successful post is recorded in `<state file>.posted.json` (webhooks are stored as a short hash, never the URL), so rerunning the script skips the recorded posts and posts only what is left. A post can still be duplicated in a rare case: Discord accepted it but the reply was lost (timeout) or the script stopped before recording it. If the record file cannot be read, the script stops without posting; check it, or delete it to post everything again. The record is deleted once the date is saved.

## Contributing

Contributions, feature requests, and bug reports are welcome! Feel free to fork the repository, make your changes, and submit a pull request to improve `apsbot`.
