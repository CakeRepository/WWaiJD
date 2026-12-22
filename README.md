# Athelstan (WWAIJD)

An AI Bible study helper that answers questions from Scripture using RAG (Retrieval Augmented Generation) and shows the passages it used. It is named after [Æthelstan](https://en.wikipedia.org/wiki/%C3%86thelstan), a king remembered as a patron of learning. It says plainly that it is a program: not Jesus, a pastor or a counselor.

## ✨ Features

- 📖 **Grounded in Scripture** - All answers based on the Bible (35+ translations available!)
- 🤖 **Advanced AI** - Uses Ollama with Gemma embeddings and Gemma 4 e2b (`gemma4:e2b`)
- 🔍 **Smart Retrieval** - RAG pipeline finds the most relevant passages
- 💬 **Beautiful Interface** - Clean, responsive web UI with gradient design
- 📚 **Bible Reader** - Built-in Bible browser to read any book, chapter, or verse
- 📜 **Multiple Versions** - KJV, ESV, NIV, NLT, NASB, NKJV, and 30+ more translations
- ⚡ **Real-time Streaming** - Watch responses generate in real-time
- 🎯 **Context-Aware** - Retrieves top 5 most relevant passages for each question
- 🌐 **REST API** - Easy integration with other applications

## 🚀 Quick Start

### Prerequisites

- **Python 3.8+**
- **[Ollama](https://ollama.com/)** installed locally
- Required Ollama models:
  ```bash
  ollama pull embeddinggemma
   ollama pull gemma4:e2b
  ```

### Installation

1. **Clone the repository**
   ```bash
   git clone https://github.com/CakeRepository/WWaiJD.git
   cd WWaiJD
   ```

2. **Install Python dependencies**
   ```bash
   pip install -r requirements.txt
   ```

3. **Download Bible versions**
   ```bash
   # Download popular versions (KJV, ESV, NIV, NLT, NASB, NKJV, etc.)
   python download_bibles.py
   
   # Or download ALL 35+ available versions
   python download_bibles.py --all
   ```

4. **Run setup check** (optional but recommended)
   ```bash
   python startup_check.py
   ```

5. **Build the vector database** (first time only - takes 10-30 minutes)
   ```bash
   python build_embeddings.py
   ```
   This processes all Bible versions and creates searchable embeddings.

6. **Run the application**
   ```bash
   python app.py
   ```

7. **Open your browser** to `http://localhost:5000`

### Windows PowerShell Quick Setup
```powershell
.\setup.ps1
```

## 💡 Usage

### Web Interface
1. Visit `http://localhost:5000`
2. Type your question in the search bar
3. Select your preferred Bible version
4. Examples:
   - "What should I do when someone wrongs me?"
   - "How can I find peace in difficult times?"
   - "What does it mean to love my neighbor?"
   - "How should I treat my enemies?"

### Bible Reader
- Click "Read the Bible" button
- Browse by Testament → Book → Chapter
- Search for specific passages
- View verses with verse numbers
- Switch between translations

### API Usage
```bash
# POST to /api/ask
curl -X POST http://localhost:5000/api/ask \
  -H "Content-Type: application/json" \
  -d '{"question": "What should I do when someone wrongs me?", "version": "kjv"}'

# Streaming endpoint
curl -X POST http://localhost:5000/api/ask-stream \
  -H "Content-Type: application/json" \
  -d '{"question": "How can I find strength?", "version": "esv"}'
```

## 📁 Project Structure

```
wwaijd/
├── app.py                    # Flask pages and API
├── rag_pipeline.py           # Finds passages, builds prompts, talks to Ollama
├── queue_manager.py          # One AI job at a time, with a bounded waiting line
├── background.py             # Writes topic overviews and devotionals off the page request
├── safety.py                 # Input checks, safe Markdown, rate limits, care note
├── verse_search.py           # Finds passages by meaning across all translations
├── tracing.py                # Request IDs and the traffic log
├── traffic_report.py         # Reads the traffic log
├── moderate_prayers.py       # Approve or delete prayer requests
├── database.py               # SQLite: shares, prayers, topics, devotionals, visits
├── bible_utils.py, json_bible_utils.py
├── build_embeddings.py, download_bibles.py, startup_check.py, setup.ps1
├── templates/                # Pages; files starting with _ are shared parts
├── static/site.js            # Every page: reading mode, sharing, menus
├── static/script.js          # The chat on the home page
├── tests/                    # pytest suite, with stand-ins for Ollama and ChromaDB
├── bible-data/               # Bible data directory
│   └── json/                 # JSON Bible versions
│       ├── kjv.json          # King James Version
│       ├── esv.json          # English Standard Version
│       ├── niv.json          # New International Version
│       └── [35+ more...]     # Other translations
└── chroma_db/                # Vector database (generated after setup)
```

## 🔧 Technology Stack

- **Backend**: Flask (Python web framework)
- **Vector Database**: ChromaDB (stores Bible embeddings)
- **Embeddings**: Ollama Gemma (converts text to vectors)
- **LLM**: Ollama Gemma 4 e2b (`gemma4:e2b`) (generates compassionate responses)
- **Data Source**: [arron-taylor/bible-versions](https://github.com/arron-taylor/bible-versions) (35+ English translations)
- **Frontend**: HTML5, CSS3, Vanilla JavaScript
- **Server**: Waitress (production-ready WSGI server)

## 🎯 How It Works

1. **User asks a question** → "What should I do when someone wrongs me?"
2. **Suggestions** → Gemma 4 proposes wording and references to look for. They only steer the search.
3. **Verse search** → The question is matched against every translation at once, and the best 5 passages come back in the reader's own
4. **Context building** → Passages formatted with references
5. **AI response** → Gemma 4 e2b generates a scholarly answer as Athelstan
6. **Display** → Answer shown with scripture references for transparency

## 🛠️ Running the site

### Check how well verse search works

```bash
python measure_search.py           # how often it finds well-known passages
```

Run it before and after changing the search. The site loads all passage vectors at startup (the whole site then uses about 1 GB of memory).

### See who visited and what used the AI

Every page request and AI job is one JSON line in `logs/traffic.jsonl`. It holds no IP addresses, query strings or questions.

```bash
python traffic_report.py              # the last 24 hours
python traffic_report.py --ai         # each AI job, and the visit that started it
python traffic_report.py --id CODE    # one request; CODE is on error pages and in X-Request-ID
```

### Review prayer requests

New requests stay hidden until someone approves them.

```bash
python moderate_prayers.py                # list waiting requests
python moderate_prayers.py wall           # list requests already public
python moderate_prayers.py approve ID
python moderate_prayers.py delete ID
```

### Settings (environment variables)

| Name | Default | Purpose |
|------|---------|---------|
| `WWAIJD_PORT` | `5000` | Port to listen on |
| `WWAIJD_SITE_URL` | `https://wwaijd.org` | Address used in links and sitemaps |
| `WWAIJD_TRUSTED_PROXY` | `127.0.0.1` | Address of the reverse proxy whose `X-Forwarded-For` is believed |
| `WWAIJD_DB` | `wwaijd.db` | Database file |
| `WWAIJD_LOG_DIR` | `logs` | Where the traffic log goes |

If the proxy runs on another machine and `WWAIJD_TRUSTED_PROXY` does not match it, every visitor shares the proxy's address.

### Update a running copy

Back up `wwaijd.db`, pull, run `pip install -r requirements.txt` (there are new packages), then restart `app.py`. New database tables and columns are added at startup. Topic pages gather their verses on the first visit after the update. Requests that were on the prayer wall before reviews existed stay there, so read them once with `python moderate_prayers.py wall`.

### Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
python tests/demo_server.py    # the site with a stand-in AI, on port 5055
```

## 📚 Additional Documentation

- **[SETUP.md](SETUP.md)** - Detailed installation and setup guide

## 🐛 Troubleshooting

| Problem | Solution |
|---------|----------|
| "Ollama not running" | Start Ollama application |
| "Model not found" | Run `ollama pull embeddinggemma` and `ollama pull gemma4:e2b` |
| "Vector DB not found" | Run `python build_embeddings.py` |
| Port 5000 in use | Set the `WWAIJD_PORT` environment variable |
| Slow first response | Models loading into memory (normal) |

Run `python startup_check.py` to diagnose setup issues.

## 🙏 About

This project demonstrates how AI can be used to make ancient wisdom more accessible and provide spiritual guidance grounded in scripture. Answers are written from retrieved Bible passages, which are shown so readers can check them. The model can still be wrong.

## 👨‍💻 Author

**Justin Trantham**  
🌐 [FlowDevs.io](https://www.flowdevs.io/team/justin-trantham)

## ☕ Support

If you find this project helpful, consider supporting its development:

[![Buy Me A Coffee](https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png)](https://buymeacoffee.com/wwaijd)

## 📄 License

This project is open source. The King James Bible text is in the public domain.
