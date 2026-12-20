# Geopolitics Daily Brief

A small research agent that collects recent headlines from several Google News RSS searches, groups similar coverage, ranks stories by freshness and distinct-publisher coverage, and returns the five leading topics with links.

## Run

The project uses only the Python standard library. From PowerShell in this folder:

```powershell
& .\.venv\Scripts\Activate.ps1
python .\geopolitics_agent.py
```

Useful options:

```powershell
python .\geopolitics_agent.py --hours 12 --limit 5
python .\geopolitics_agent.py --json
python .\geopolitics_agent.py --no-llm
```

## Web dashboard

Start the local dashboard, then open `http://127.0.0.1:8765`:

```powershell
python .\geopolitics_agent.py --serve
```

The dashboard displays five ranked topics, source links, and 24-hour, 3-day, and 7-day views. It listens on localhost only by default.

The no-key mode uses the publishers' RSS descriptions and always includes source links. For AI-written summaries, set an OpenAI API key and optionally choose a model:

```powershell
$env:OPENAI_API_KEY = "your-key"
$env:OPENAI_MODEL = "gpt-4o-mini"
python .\geopolitics_agent.py
```

The optional summarizer is instructed to use only retrieved reporting. It is not a substitute for reading the linked articles; RSS availability and publisher coverage can vary.

## Tests

```powershell
python -m unittest discover -s tests -v
```

The tests are offline and cover RSS parsing, headline clustering, source-coverage ranking, and recency filtering.