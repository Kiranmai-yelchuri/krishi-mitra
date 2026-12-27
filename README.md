# KrishiMitra

KrishiMitra is a bilingual (**English** & **Telugu / తెలుగు**) full-stack AI agricultural assistant that helps farmers diagnose crop leaf issues from photos, ask document-grounded farming questions via text or voice, track weather advisories, view crop health history, download Unicode PDF reports, and explore central and Andhra Pradesh government schemes.

---

## Key Features

- **Crop Image Diagnosis (`POST /upload`)** — Upload a leaf photo with optional crop type, growth stage, and symptoms to receive structured observations, possible diseases, immediate actions, prevention steps, treatment schedule guidance, crop mismatch warnings, and healthy-crop detection.
- **Document-Grounded RAG Chatbot (`POST /chat`)** — Answers farming questions strictly from trusted ICAR reference PDFs indexed with TF-IDF + FAISS and served via Groq LLM with verified source citations.
- **Bilingual Voice Input & Playback (`POST /transcribe`, `POST /tts`)** — Transcribes Telugu/English farmer audio with Groq Whisper (`whisper-large-v3`) and provides MP3 text-to-speech playback via `gTTS` when a browser lacks a native voice.
- **Downloadable PDF Reports (`POST /report`)** — Generates structured English and Telugu PDF advisory reports (with bundled `Noto Sans` and `Noto Sans Telugu` fonts) including summaries, symptoms, treatment & spray schedule tables, prevention steps, and disclaimers.
- **Weather-Based Advisory (`GET /weather`)** — Fetches live current conditions and 5-day daily forecasts from Open-Meteo (by coordinates or geocoded location name) paired with separate threshold-based farming reminders.
- **User Auth & Profile (`POST /auth/*`)** — JWT authentication with `bcrypt`-hashed passwords, profile editing, password change/reset flow, and account deletion backed by MongoDB.
- **Crop Health History (`GET /history`, `GET /history/{record_id}`)** — Automatically saves diagnosis metadata for authenticated uploads (no raw image bytes stored) with strict per-user isolation and pagination.
- **Government Schemes Explorer & Chat (`POST /schemes/chat`)** — Grounded Q&A and UI directory covering central & AP schemes (`PM-KISAN`, `PMFBY`, `Annadata Sukhibhava / Rythu Bharosa`, `Soil Health Card`, `PM-KUSUM`, `KCC`).

---

## Tech Stack

| Layer | Technologies |
| --- | --- |
| **Frontend** | React 19, Vite, React Router 7, Tailwind CSS 4, Lucide React |
| **Backend API** | FastAPI, Pydantic v2, Uvicorn, HTTPX, `fpdf2`, `gTTS`, PyJWT, `bcrypt` |
| **Database** | MongoDB (async `motor` / `pymongo`) |
| **AI & RAG** | Groq API (Vision, `openai/gpt-oss-20b`, Whisper `whisper-large-v3`), FAISS, scikit-learn TF-IDF, `pypdf`, Pillow |
| **External APIs** | Open-Meteo Weather & Geocoding APIs |
| **Observability** | Langfuse (optional in `ai_service/`), Prometheus config (`backend/monitoring/`) |
| **Testing** | `pytest`, FastAPI `TestClient`, Pyrefly |

---

## Project Structure

```text
KrishiMitra/
├── frontend/                     # React + Vite web application
│   ├── src/
│   │   ├── components/           # Chatbot, diagnosis, history, reports, schemes, weather, voice, upload, common
│   │   ├── contexts/             # AuthContext, LanguageContext (en/te)
│   │   ├── data/                 # Verified government schemes catalogue
│   │   ├── hooks/                # useVoiceInput, useSpeechOutput
│   │   ├── pages/                # Landing, Login, Home, Diagnosis, Chatbot, Weather, Reports, Schemes, Profile
│   │   └── services/             # API client & endpoint service modules
│   ├── tests/                    # Frontend unit tests
│   ├── .env.example
│   └── package.json
├── backend/                      # FastAPI platform & API server
│   ├── app/
│   │   ├── assets/fonts/         # Bundled NotoSans & NotoSansTelugu TTF fonts
│   │   ├── database/             # Async MongoDB client (mongodb.py)
│   │   ├── routers/              # auth, upload, chat, transcribe, tts, report, weather, history, schemes
│   │   ├── schemas/              # Pydantic v2 models (auth, phase1, phase2)
│   │   ├── services/             # weather, history, schemes, auth security, PDF report, legacy AI helpers
│   │   ├── config.py             # Environment-driven settings
│   │   └── main.py               # FastAPI entry point, CORS, lifespan, router registration
│   ├── monitoring/               # Prometheus scrape config
│   ├── tests/                    # Auth, Phase 1, and Phase 2 pytest suites
│   ├── .env.example
│   └── requirements.txt
├── ai_service/                   # Reusable AI & RAG pipeline package
│   ├── modules/                  # vision_diagnosis, multimodal_analysis, rag_pipeline, voice_transcribe,
│   │                             # report_payload, weather_advisory, crop_health_monitor
│   ├── knowledge_base/
│   │   └── agriculture/          # Official ICAR PDFs and sample disease guides
│   ├── index_store/              # Persisted FAISS index, TF-IDF vectorizer, and chunk metadata (gitignored)
│   ├── config.py                 # Env-driven AI/RAG settings
│   ├── groq_client.py            # Groq API wrapper, retries, JSON extraction
│   ├── image_utils.py            # Validation, blur/brightness screening, base64 encoding
│   ├── language.py               # English/Telugu detection & bilingual query bridge
│   ├── observability.py          # Optional safe Langfuse wrapper
│   ├── schemas.py                # Shared Pydantic v2 AI/RAG contracts
│   ├── api_contract.py           # Optional standalone FastAPI router factory
│   └── tests/                    # AI/RAG, weather, health monitor, and structured diagnosis tests
├── scripts/
│   ├── verify_groq.py            # Verify Groq API access & model availability
│   ├── generate_sample_pdfs.py   # Generate sample Tomato/Chilli/Cotton PDFs
│   └── build_rag_index.py        # Build FAISS index in ai_service/index_store/
├── pyproject.toml                # Package metadata, pytest & Pyrefly config
├── requirements.txt              # Root AI/RAG dependencies
└── .env.example
```

---

## Quick Start

### 1. Python environment & dependencies

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -r backend/requirements.txt
```

### 2. Configure environment variables

- **Root & Backend** — copy `.env.example` to `.env` in `backend/` (and optionally repo root for scripts) and fill in your values:
  ```powershell
  Copy-Item backend\.env.example backend\.env
  ```
  Key variables:
  - `GROQ_API_KEY` — Required for diagnosis, RAG chat, voice transcription, and live schemes chat.
  - `MONGODB_URI`, `MONGODB_DB_NAME` — MongoDB Atlas/local connection (app starts gracefully without DB if unset).
  - `JWT_SECRET`, `JWT_ALGORITHM`, `JWT_EXPIRE_MINUTES`, `RESET_CODE_EXPIRE_MINUTES` — Required for `/auth/*`.
  - `ALLOWED_ORIGINS` — Comma-separated CORS origins (default: `http://localhost:5173,http://127.0.0.1:5173`).
  - `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` — Optional tracing.

- **Frontend** — copy `frontend/.env.example` to `frontend/.env`:
  ```powershell
  Copy-Item frontend\.env.example frontend\.env
  ```
  - `VITE_API_URL` — Backend base URL (default: `http://127.0.0.1:8000`).

### 3. Verify Groq & build the RAG knowledge base index

```powershell
python scripts/verify_groq.py
python scripts/build_rag_index.py
```

*(If no PDFs are present, generate sample guides first with `python scripts/generate_sample_pdfs.py`.)*

### 4. Run the backend

```powershell
cd backend
..\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

- API base: `http://127.0.0.1:8000`
- Interactive Swagger docs: `http://127.0.0.1:8000/docs`

### 5. Run the frontend

```powershell
cd frontend
npm install
npm run dev
```

- App URL: `http://localhost:5173`

---

## API Overview

| Method & Path | Auth | Description |
| --- | --- | --- |
| `GET /health` | No | Service health check |
| `POST /auth/register`, `POST /auth/login` | No | Account creation and JWT login |
| `GET /auth/me`, `PATCH /auth/me`, `DELETE /auth/me` | Bearer JWT | View, update, or delete profile |
| `POST /auth/change-password` | Bearer JWT | Change password for signed-in user |
| `POST /auth/forgot-password`, `POST /auth/reset-password` | No | Reset code generation and password reset |
| `POST /upload` | Optional JWT | Leaf image diagnosis + multimodal analysis (auto-saves history when authenticated) |
| `POST /chat` | No | Document-grounded agricultural RAG chatbot (`en`/`te`) |
| `POST /transcribe` | No | Audio transcription via Groq Whisper (`en`/`te`) |
| `POST /tts` | No | MP3 text-to-speech playback (`en`/`te`) |
| `POST /report` | No | Downloadable structured English/Telugu PDF report |
| `GET /weather` | No | Current conditions, 5-day forecast & advisories via Open-Meteo |
| `GET /history`, `GET /history/{record_id}` | Bearer JWT | Paginated user-isolated crop health history |
| `POST /schemes/chat` | No | Grounded central & AP government schemes assistant (`en`/`te`) |

---

## Testing & Verification

- **Backend tests (offline, mocked external APIs & DB):**
  ```powershell
  cd backend
  ..\.venv\Scripts\python.exe -m pytest -v
  ```
- **AI & RAG tests:**
  ```powershell
  pytest -v
  ```
- **Frontend unit tests & build:**
  ```powershell
  cd frontend
  npm run build
  ```
- **Static type check:**
  ```powershell
  pyrefly check backend
  ```

---

## Safety & Grounding Guarantees

- Diagnosis responses strictly separate **observed symptoms** from **inferred diseases** and always include non-diagnostic disclaimers (`"Possible, not confirmed. Not a calibrated medical-style probability; expert consultation may be needed."`).
- Healthy leaf images explicitly report `"No disease detected"` / `"వ్యాధి ఏదీ కనిపించలేదు"` instead of inventing conditions, and mismatched crop selections display a prominent warning.
- Agricultural RAG responses return only citations verified against retrieved document chunks and recommend consulting a local KVK or Agricultural Officer when evidence is insufficient.
- Government schemes Q&A is grounded strictly in the verified catalogue and directs farmers to official portals for the latest installment dates or policy changes.
- Weather responses keep current conditions, forecast entries, and rule-based advisory notes strictly separate with original Open-Meteo units and timestamps.
