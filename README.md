# Printing AI Agent

### Conversational AI for print sales, customer service and operations

**Designed and developed by Ann Miqdad · TechBots**

Printing AI Agent is a WhatsApp-first sales automation system built for the printing industry. It combines large language models, voice transcription, document intelligence, a persistent business knowledge base and a human-in-the-loop administration workflow in one deployable application.

The project originated from a real printing-business implementation. Its objective is to handle repetitive sales conversations, collect the information needed for a print quotation, retrieve approved prices and product knowledge, and connect customers with a human operator when a decision requires one.

> **Repository scope:** This is a sanitized public-source snapshot, not an active customer-facing service. Production credentials, customer conversations, real catalogs, business media and database backups are intentionally excluded.

[Features](#features) · [Technology stack](#technology-stack) · [Architecture](#architecture) · [Deployment](#deployment) · [Tests](#tests) · [Roadmap](#roadmap)

## Features

| Module | Implemented capabilities |
| --- | --- |
| Conversational sales | Context-aware WhatsApp replies, printing requirements collection, product and approved-price lookup, and business-rule-based escalation. Tailored to Jordanian Arabic and JOD pricing. |
| AI management assistant | Authorized administrators can use natural-language WhatsApp commands to manage prices, rules, knowledge, media, replies, customer records, existing order statuses and reminders. |
| Human-in-the-loop inbox | Search and browse customer conversations, read messages and attachments, draft and send manual replies, take over a chat, resume AI automation, and answer or dismiss pending questions. |
| Multimodal input | Processes text, images, documents and voice notes. Approved reference files can be reused in customer conversations. Video attachments are handled as files; video understanding is not claimed. |
| Speech-to-text | OpenAI audio transcription or local faster-whisper, with Arabic/English detection, confidence metadata and fallback behavior. |
| Document intelligence | Text extraction from PDF, Word, Excel, CSV and supported text formats, with Arabic/English OCR for scanned PDF pages. |
| Business knowledge | Database-backed approved prices, product information, administrator rules, knowledge items and reference media. Proposed prices are kept separate from approved prices. |
| Operations | Persistent message and delivery status records, pending questions, existing orders, reminders, admin action logs and operational issue review. |
| Deployment | Containerized Python application, PostgreSQL storage, HTTPS reverse proxy, health checks, persistent volumes and backup/import utilities. |

### How a customer conversation works

1. A customer sends a WhatsApp message, voice note, image or document.
2. The webhook verifies the Meta signature and persists the event in a database-backed job queue.
3. A background worker claims the job, deduplicates incoming messages and routes the sender as a customer or authorized administrator.
4. The media pipeline extracts text or analyzes supported content when needed. The sales assistant receives relevant conversation history, rules, approved prices and knowledge.
5. The AI service validates the proposed decision and prepares customer-facing wording. A missing eligible business answer may create a pending administrator question instead of an invented quotation.
6. The system sends the reply through the WhatsApp Cloud API and records delivery information. An operator can take over or resume AI for an individual conversation.

### Human oversight

Administrators can maintain business instructions and reference material without editing source code. Sensitive administrative changes and selected outbound actions use a confirmation workflow; management actions are recorded. Human takeover pauses AI replies for that customer. These mechanisms are safeguards, not a guarantee of perfect model behavior or authorization under every circumstance.

## Technology stack

| Layer | Technologies | Purpose |
| --- | --- | --- |
| Language and backend | Python 3.12, FastAPI, Uvicorn, Pydantic | HTTP API, webhook ingestion, validation and admin endpoints |
| Conversational AI | Anthropic Claude API / SDK; OpenAI Responses API via HTTP | Configurable chat provider, structured AI decisions, image descriptions and customer-facing responses |
| Speech recognition | OpenAI Audio Transcriptions API, faster-whisper (Whisper small, CPU INT8), FFmpeg | Voice-note transcription, audio conversion and local fallback |
| Messaging | Meta WhatsApp Business Platform / Cloud API, Graph API, Requests | Inbound webhook processing, customer/admin messaging, media and delivery status |
| Database | PostgreSQL 17, Psycopg 3 | Persistent relational data, job processing, conversation state and transaction-backed claims |
| Administration UI | HTML, CSS and vanilla JavaScript | Browser-based inbox, conversation search, replies, AI takeover and operational review |
| Document processing | pypdf, python-docx, openpyxl, xlrd, Pillow, Poppler, Tesseract OCR (Arabic + English), Antiword | File extraction, scanned PDF recognition, spreadsheet parsing and image preparation |
| Infrastructure | Docker, Docker Compose, Caddy, Linux | Reproducible build, reverse proxy, HTTPS, health checks and persistent media/database volumes |
| Development and QA | pytest, HTTPX, Ruff, Git, GitHub | Regression tests, API testing support, static checks and version control |

The project runs as a custom Python application rather than depending on a low-code orchestration platform. PostgreSQL is the active database; the compatibility layer and migration utilities support the transition from a legacy implementation.

## Architecture

The current topology uses one application worker with asynchronous background loops and database-backed jobs. LLM calls are provider-selectable, while voice transcription may independently use a local model.

```mermaid
flowchart TD
    WA["Customer / Administrator<br/>WhatsApp Business"] <-->|"Cloud API"| META["Meta Graph API"]
    META -->|"Signed webhook"| API["FastAPI / Uvicorn"]
    API -->|"Enqueue"| DB[("PostgreSQL 17")]
    DB -->|"Claim jobs"| JOB["Background workers"]
    JOB --> ROUTE{"Sender routing"}
    ROUTE --> SALES["Sales assistant"]
    ROUTE --> ADMIN["Management assistant"]
    JOB --> MEDIA["Media processing"]
    MEDIA --> STT["OpenAI transcription / local Whisper"]
    MEDIA --> DOC["Document extraction / OCR / vision"]
    SALES <--> LLM["Anthropic Claude or OpenAI"]
    ADMIN <--> LLM
    SALES <--> DB
    ADMIN <--> DB
    MEDIA <--> STORE[("Private media storage")]
    SALES --> DELIVERY["Messaging and delivery"]
    ADMIN --> DELIVERY
    DELIVERY --> META
    UI["Authenticated Admin Inbox"] <--> API
    DB -->|"Scheduled reminders"| DELIVERY
```

### Engineering design

- **Separation of concerns:** Messaging, AI decision logic, media processing, administration and persistence are separate modules.
- **Durable processing:** Webhook payloads and scheduled reminders are persisted, claimed and tracked, with bounded retry handling and interrupted-work recovery.
- **Conversation consistency:** Incoming message identifiers and conversation locks help prevent duplicate handling and conflicting responses.
- **Grounded responses:** Pricing, business knowledge, active rules and approved reference media are retrieved from the database and passed into the AI workflow.
- **Defense in depth:** HMAC webhook verification, authenticated inbox, administrator phone allowlist, explicit confirmation records, input size limits and checks against common internal-instruction leakage patterns.
- **Operational resilience:** Local speech-to-text fallback, database health checks, restart policies and private backup tooling. Horizontal scaling and production-grade monitoring require additional engineering.

### Repository structure

| File or directory | Responsibility |
| --- | --- |
| `main.py` | FastAPI entry point, webhook lifecycle, routing and background workers |
| `ai_service.py` | Provider abstraction, prompts, decision validation, response generation and vision |
| `admin_agent.py` | Natural-language administrator commands and confirmations |
| `admin_dashboard.py`, `templates/admin_inbox.html` | Authenticated web inbox and conversation controls |
| `media_service.py` | Media downloads, local storage, extraction and voice transcription |
| `whatsapp_service.py`, `messaging_service.py` | Graph API integration, media delivery, message persistence and status |
| `database.py`, `postgres_compat.py` | Database schema, persistence, job claims and compatibility layer |
| `config.py`, `.env.example` | Runtime configuration and safe credential placeholders |
| `Dockerfile`, `docker-compose*.yml`, `Caddyfile` | Container and server deployment |
| `import_master_data.py`, `import_legacy_export.py`, `backup_database.py` | Business data import and database backup |
| `tests/`, `preflight.py`, `postgres_smoke.py`, `voice_smoke.py` | Regression tests, environment and integration smoke checks |

### API surface

| Endpoint | Function |
| --- | --- |
| `GET /`, `GET /health` | Service and database health checks |
| `GET /webhook`, `POST /webhook` | Meta webhook verification and event ingestion |
| `GET /admin` | Authenticated inbox UI |
| `/admin/api/conversations` | Conversation search, details, replies, uploads, drafts and takeover/resume actions |
| `/admin/api/pending`, `/admin/api/issues` | Pending questions and operational review |
| `/admin/api/media/{media_id}` | Authenticated access to stored media |

## Deployment

### Requirements

- Docker with Docker Compose v2 on a server you control.
- A registered WhatsApp Business Cloud API number and Meta app credentials.
- An Anthropic or OpenAI API key with access to your selected model.
- A domain pointing to your host for the Caddy deployment, and HTTPS connectivity.
- A minimum starting recommendation of 2 vCPUs and 4 GB RAM if using local Whisper. Real capacity depends on traffic and model size.

### 1. Configure your environment

```bash
cp .env.example .env
chmod 600 .env
```

Edit the private `.env` on your host. Never include it in Git.

| Configuration | Purpose |
| --- | --- |
| `DOMAIN` | Production hostname (without the HTTPS prefix). |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | Database credentials; choose a strong unique password. |
| `WHATSAPP_VERIFY_TOKEN` | Your webhook verification token. |
| `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `META_APP_SECRET` | Authorized Meta integration parameters. |
| `META_GRAPH_VERSION` | Supported Graph API version for your Meta app. |
| `AI_PROVIDER` | `anthropic` or `openai`. |
| `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` | Anthropic credentials and your available model ID. |
| `OPENAI_API_KEY`, `OPENAI_CHAT_MODEL`, `OPENAI_TRANSCRIBE_MODEL` | OpenAI credentials and available model IDs. |
| `ADMIN_1_NUMBER`, `ADMIN_2_NUMBER` | Two distinct trusted administrator phone numbers, international digits only. |
| `ADMIN_1_NAME`, `ADMIN_2_NAME` | Administrator display names and natural-language routing labels. |
| `ADMIN_DASHBOARD_USERNAME`, `ADMIN_DASHBOARD_PASSWORD` | Private admin inbox credentials (password at least 16 characters). |

The provider model and Graph API defaults reflect the extracted implementation; replace them with IDs supported by your own accounts. Existing installations can still set the legacy administrator number environment variables, but should configure names explicitly. Do not point a fresh deployment at a production database until you have reviewed the configuration and backed it up.

### 2. Build and start

```bash
docker compose -f docker-compose.production.yml up -d --build
docker compose -f docker-compose.production.yml exec app python preflight.py
docker compose -f docker-compose.production.yml exec app python postgres_smoke.py
```

The production Compose file exposes Caddy on ports 80 and 443; PostgreSQL is internal. The Docker build downloads the local Whisper small model. For local development, the standard Compose file binds the app and database to localhost.

Keep a single app worker with the current embedded webhook and reminder worker design. Evaluate queue coordination before horizontally scaling.

### 3. Configure the WhatsApp webhook

In the Meta app's WhatsApp webhook settings, set the callback URL to:

```text
https://YOUR_DOMAIN/webhook
```

Use the verification token from your private configuration and subscribe to WhatsApp message events. Keep `REQUIRE_META_SIGNATURE=true` in production.

After configuration, test a consented customer conversation and confirm the incoming event, response, admin takeover and subsequent AI resume. For a number that must also work in the native WhatsApp Business app, see [phone setup notes](WHATSAPP_PHONE_SETUP.md) and verify eligibility before changing its registration.

### 4. Open the inbox

```text
https://YOUR_DOMAIN/admin
```

Sign in with the private dashboard credentials. Restrict admin access (for example with an additional identity-aware access control layer) and keep the webhook reachable by Meta. The API exposes a database health check at `/health`.

## Business data and backups

A new deployment starts with an empty customer database. Auto-import of private data is disabled by default. The project includes import utilities for a compatible, operator-supplied catalog workbook and legacy JSON export, but **no real migration files**.

A compatible master workbook has a `Products_Master` sheet (including `Product` and optional `Active`, `Status`, specifications and other catalog columns) and optionally an `AI_Field_Guide` sheet. Review the importer before supplying data. To import a privately held workbook, copy it to the running container and run the import command:

```bash
docker compose -f docker-compose.production.yml cp ./private_catalog.xlsx app:/tmp/master_catalog.xlsx
docker compose -f docker-compose.production.yml exec app python import_master_data.py --file /tmp/master_catalog.xlsx
docker compose -f docker-compose.production.yml exec app rm /tmp/master_catalog.xlsx
```

Approved prices are managed separately by administrators. The system must not present unapproved suggestions as binding quotations.

Create a private database backup and separately back up media files under `runtime/media/`:

```bash
docker compose -f docker-compose.production.yml exec app \
  python backup_database.py --output /data/backups/printing_agent.dump
```

Store encrypted or access-restricted backups outside this repository.

## Voice notes and AI providers

Use `VOICE_TRANSCRIPTION_PROVIDER=auto` and `LOCAL_WHISPER_ENABLED=true` to try OpenAI transcription first when configured, then use local Whisper after API failure. For local-only transcription set `VOICE_TRANSCRIPTION_PROVIDER=local`. Local transcription has Arabic/English detection and confidence metadata; the current conversation handler does not yet enforce a confirmation dialogue for every medium-confidence transcript.

Run a voice smoke test with an operator-provided test clip. Copy it into the container first:

```bash
docker compose -f docker-compose.production.yml cp ./test-voice.ogg app:/tmp/test-voice.ogg
docker compose -f docker-compose.production.yml exec app python voice_smoke.py /tmp/test-voice.ogg
docker compose -f docker-compose.production.yml exec app rm /tmp/test-voice.ogg
```

To switch chat providers, set `AI_PROVIDER` and the corresponding key/model, then recreate the app container.

## Tests

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q tests
```

The offline tests use synthetic inputs and do not require production customer records. Before a production rollout, also run the database, voice and real Meta delivery smoke checks described above.

## Privacy and responsible deployment

- This is source code, not a connected live service; deployment and Meta onboarding are separate.
- Keep secrets, customer identifiers, conversations, catalogs, media and database exports out of Git and the Docker build context.
- AI API requests can contain conversation or document content. Establish appropriate consent, retention, access controls and provider data-processing settings for your business.
- Use consented outreach and Meta-approved message templates when required. Never send unsolicited bulk campaigns.
- Use authenticated HTTPS for admin access. Rotate credentials exposed during development or handoff.
- Instagram Messenger integration, automatic spreadsheet sync, and scheduled business reporting are potential extensions, not verified features of this snapshot.

## Roadmap

Potential next-stage development (not implemented or verified in the current snapshot):

- Unified Messenger and Instagram direct-message channels.
- Scheduled management reports and live spreadsheet synchronization.
- More robust low-confidence voice-note clarification and regional language evaluation.
- Expanded sales analytics, campaign approvals and catalog workflows.
- Coordinated multi-worker processing, monitoring and deployment automation.

## Project status and license

This is a public-source version of an existing project, not a production deployment. No open-source license is granted by this repository; public visibility does not itself authorize copying or redistribution. Review usage rights with the project author and applicable third-party dependency licenses.
