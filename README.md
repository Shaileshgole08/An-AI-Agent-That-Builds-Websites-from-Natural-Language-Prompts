# WebCraft AI — Autonomous Website Builder Agent

An autonomous AI agent that turns natural language prompts into complete, responsive, self-contained HTML5/CSS3/JS websites — and lets you iteratively refine them through conversation. Powered by **Google Gemini Function Calling** and **Flask** (SSE streaming).

---

## How the Agent Works

Unlike a single-shot prompt wrapper, WebCraft runs a multi-step **ReAct Tool-Use Loop**:

1. **Understand & Clarify (Optional)**: If your prompt is already descriptive, the agent starts building immediately. Only when essential context is missing does it call `ask_user` (and you can always click **Skip & Build Now**).
2. **Design Planning (`create_design_plan`)**: Chooses a cohesive aesthetic, color palette, typography pairing, page sections, and interactive JS features.
3. **Code Generation (`write_website`)**: Builds a complete self-contained HTML5 website with modern CSS variables, responsive `@media` queries, Google Fonts, and interactive JavaScript.
4. **Self-Validation (`validate_website`)**: Audits the generated HTML/CSS/JS for DOCTYPE, viewport meta, tag balance, CSS/JS brace integrity, semantic landmarks, accessibility, and placeholder text — and automatically repairs any issues with `patch_website`.
5. **Conversational Iteration (`read_website` + `patch_website`)**: After generation, keep chatting to add sections, change colors, adjust layouts, or fix bugs, with full **version history (`v1`, `v2`, ...)** and **Desktop / Tablet / Mobile** live preview.

---

## Setup

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Configure your API key

Set your key in `.env`:

```
GEMINI_API_KEY=your_key_here
```

Optionally override the Gemini model in `.env`:

```
GEMINI_MODEL=gemini-3.1-flash-lite
```

### 3. Run the server

```bash
python app.py
```

Open your browser at **http://localhost:5000**

---

## Project Structure

```
website-agent/
├── app.py                 # Flask server — SSE agent stream, session/version APIs, live preview
├── agent.py               # Autonomous ReAct agent loop using Gemini tool calling
├── tools.py               # Agent tool declarations & HTML/CSS/JS static validator
├── test_agent.py          # Pytest suite covering tools, agent loop, and Flask routes
├── requirements.txt       # Python dependencies (Flask, flask-cors, httpx, python-dotenv)
├── .env                   # API key & optional model config
├── templates/
│   └── index.html         # Agent studio UI (live tool trace, preview, code)
└── static/
    ├── css/style.css      # Dark-theme responsive stylesheet
    └── js/app.js          # SSE stream consumer, version switcher, viewport toggles
```

---

## API Endpoints

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/api/agent/chat` | Stream live agent reasoning, tool calls, and website updates (SSE) |
| POST | `/api/agent/reset` | Create or reset an agent session |
| GET | `/api/agent/session/<id>` | Retrieve session summary & latest HTML |
| POST | `/api/agent/session/<id>/restore` | Restore a previous generated version |
| GET | `/preview/<id>` | Serve the generated website HTML directly |
| POST | `/api/clarify` | Legacy clarify endpoint |
| POST | `/api/generate` | Legacy generate endpoint |
