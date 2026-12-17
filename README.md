<h1 align="center"> <br> <a href="https://openpecha.org"><img src="https://avatars.githubusercontent.com/u/82142807?s=400&u=19e108a15566f3a1449bafb03b8dd706a72aebcd&v=4" alt="OpenPecha" width="150"></a> <br> </h1> <h1 align="center">Buddhist AI Arena - Backend API</h1>

A robust FastAPI-based backend service for the Buddhist AI Arena evaluation platform, providing authentication, challenge management, model evaluation, and the zero-shot translation Arena.

## 🚀 Tech Stack

- **Framework:** FastAPI 0.108.0
- **Database:** PostgreSQL with SQLAlchemy 2.0+ & SQLModel
- **Authentication:** Auth0 with JWT tokens
- **Caching:** Redis 5.0+
- **Migrations:** Alembic 1.12+
- **File Storage:** AWS S3 with aioboto3
- **Background Tasks:** Threading with queue-based workers
- **Arena models:** OpenRouter (one API key for every model)
- **Evaluation:** Hugging Face datasets & evaluate library
- **Server:** Uvicorn with auto-reload

## 📋 Prerequisites

- Python 3.9 or higher (3.10+ recommended)
- PostgreSQL 12 or higher
- Redis server (local or remote)
- AWS account with S3 bucket (for file storage)
- Auth0 account and application credentials
- An OpenRouter API key (for the Arena)

## 🔧 Installation

### 1. Clone the repository

```bash
git clone <repository-url>
cd arena/backend
```

### 2. Create and activate virtual environment

**Windows:**

```bash
python -m venv .venv
.venv\Scripts\activate
```

**macOS/Linux:**

```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Set up PostgreSQL database

Create a new PostgreSQL database:

```sql
-- Connect to PostgreSQL
psql -U postgres

-- Create database
CREATE DATABASE arena_db;

-- Create user (optional)
CREATE USER arena_user WITH PASSWORD 'your_password';

-- Grant privileges
GRANT ALL PRIVILEGES ON DATABASE arena_db TO arena_user;
```

### 5. Set up Redis

**Option A: Local Redis (Recommended for development)**

**Windows:**

- Download Redis from [Redis Windows](https://github.com/microsoftarchive/redis/releases)
- Run `redis-server.exe`

**macOS:**

```bash
brew install redis
brew services start redis
```

**Linux:**

```bash
sudo apt-get install redis-server
sudo systemctl start redis
```

**Option B: Cloud Redis**

- Use services like Redis Cloud, AWS ElastiCache, or Upstash
- Get the connection URL

### 6. Configure environment variables

Create a `.env` file in the `backend` directory:

```env
# Database Configuration (Required)
DATABASE_URL=postgresql://username:password@localhost:5432/arena_db

# Redis Configuration (Required)
REDIS_URL=redis://localhost:6379/0

# Auth0 Configuration (Required)
AUTH0_DOMAIN=your-domain.auth0.com
AUTH0_CLIENT_ID=your-client-id
AUTH0_AUDIENCE=your-api-audience

# CORS Origins (Required for frontend connection)
ALLOWED_ORIGINS=http://localhost:3000,http://localhost:5173,http://127.0.0.1:3000,http://127.0.0.1:5173

# OpenRouter (Required for the Arena's Battles and Try prompt)
OPENROUTER_API_KEY=your-openrouter-api-key

# AWS S3 Configuration (Required for file uploads)
AWS_ACCESS_KEY_ID=your-aws-access-key
AWS_SECRET_ACCESS_KEY=your-aws-secret-key
AWS_BUCKET_NAME=your-bucket-name
AWS_REGION=us-east-1

# Pecha Studio Link (Optional)
STUDIO_LINK=https://studio.pecha.ai
```

### 7. Run database migrations

Initialize and run Alembic migrations to create database tables:

```bash
# Initialize Alembic (only if not already initialized)
alembic init alembic

# Run migrations to create all tables
alembic upgrade head
```

**Note:** If you encounter migration issues, you can reset the database:

```bash
# Downgrade all migrations
alembic downgrade base

# Re-run migrations
alembic upgrade head
```

## 🎯 Running the Application

### Development Mode

Start the development server with auto-reload:

```bash
# Make sure your virtual environment is activated
python main.py

# Or using uvicorn directly
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

The API will be available at:

- **API Base URL:** http://localhost:8000
- **Interactive Docs (Swagger):** http://localhost:8000/docs
- **Alternative Docs (ReDoc):** http://localhost:8000/redoc

### Production Mode

For production deployment:

```bash
uvicorn main:app --host 0.0.0.0 --port 8000 --workers 4
```

## 📁 Project Structure

```
backend/
├── alembic/                    # Database migrations
│   ├── versions/              # Migration versions
│   ├── env.py                 # Alembic environment config
│   └── script.py.mako         # Migration template
├── CRUD/                       # CRUD operations
│   ├── model.py               # Model CRUD operations
│   ├── s3_utils.py            # S3 helper functions
│   ├── upload_file_to_s3.py   # File upload logic
│   └── ground_truth_upload_s3.py
├── models/                     # SQLAlchemy ORM models
│   ├── user.py                # User model
│   ├── challenge.py           # Challenge model
│   ├── submission.py          # Submission model
│   ├── model.py               # AI Model model
│   ├── result.py              # Result model
│   ├── arena_challenge.py     # Arena Challenge model
│   ├── arena_model.py         # Arena Model (OpenRouter id, display name)
│   ├── arena_model_pool.py    # Arena Model Pool membership per Arena Challenge
│   ├── battle.py              # Battle model
│   ├── rating.py              # Arena Rating model
│   └── ...                    # Other models
├── routers/                    # API route handlers
│   ├── user.py                # User endpoints
│   ├── challenge.py           # Challenge endpoints
│   ├── submission.py          # Submission endpoints
│   ├── arena_challenges.py    # Arena Challenge endpoints (+ Try prompt)
│   ├── arena_models.py        # OpenRouter's model list, Arena Model rename
│   ├── arena_model_pool.py    # An Arena Challenge's Arena Model Pool endpoints
│   ├── battles.py             # Battle start, read, vote, quota
│   ├── battle_oversight.py    # Admin list of an Arena Challenge's Battles
│   ├── arena_leaderboard.py   # Arena Leaderboard
│   ├── tools.py               # Utility tools
│   └── ...                    # Other routers
├── schemas/                    # Pydantic schemas
│   ├── user.py                # User schemas
│   ├── challenge.py           # Challenge schemas
│   ├── submission.py          # Submission schemas
│   ├── arena_challenges.py    # Arena Challenge and Try prompt schemas
│   ├── arena_model.py         # Arena Model and Arena Model Pool schemas
│   ├── battles.py             # Battle schemas (starter and admin views)
│   ├── model_usage.py         # A model call's tokens, cost and provider
│   ├── arena_leaderboard.py   # Arena Leaderboard schema
│   └── ...                    # Other schemas
├── service/                    # Business logic services
│   ├── arena_challenges.py    # Arena Challenges and Try prompt
│   ├── arena_model_pool.py    # Arena Model Pools (one per Arena Challenge)
│   ├── battles.py             # Battle start, read, vote, quota, oversight
│   ├── arena_limits.py        # Daily Battle Limit setting
│   ├── rating.py              # Ratings (Elo) moved by Votes
│   ├── arena_leaderboard.py   # Arena Leaderboard
│   └── ...                    # Other services
├── ports/                      # Adapters to outside services (S3, GitHub, OpenRouter, clock)
│   ├── model_gateway.py       # Model gateway port and its in-memory fake
│   ├── openrouter_model_gateway.py  # The model gateway on OpenRouter
│   └── ...                    # Other ports
├── main.py                     # FastAPI application entry point
├── database.py                 # Database configuration
├── auth.py                     # Auth0 JWT authentication
├── redis_client.py             # Redis caching client
├── submission_worker.py        # Background worker for submissions
├── submission_cache.py         # Submission progress caching
├── battle_worker.py            # Background worker that generates Battles
├── requirements.txt            # Python dependencies
├── alembic.ini                 # Alembic configuration
├── .env                        # Environment variables (create this)
└── README.md                   # This file
```

## 🔑 Key Features

### Authentication & Authorization

- **Auth0 Integration:** Secure JWT-based authentication
- **Role-based Access:** Protected endpoints with user verification
- **Automatic Token Validation:** JWT signature verification with Auth0 JWKS

### Challenge Management

- **Create & Manage Challenges:** OCR, translation, and custom evaluation tasks
- **Category Organization:** Group challenges by type and domain

### Submission Processing

- **Queue-based Workers:** Non-blocking submission processing
- **Progress Tracking:** Real-time submission status via Redis cache
- **Automatic Evaluation:** Integrated evaluation metrics (BLEU, WER, etc.)
- **S3 File Storage:** Secure file upload and management

### Zero-shot Arena

- **Arena Challenges:** A translation or question-answer task in one language pair with one fixed Arena Prompt, tested with Try prompt
- **Arena Model Pool:** Each Arena Challenge has its own; admins hand-pick its OpenRouter models (at least two when creating it) and can add or remove them while it is Live
- **Arena Evaluators:** An admin can restrict an Arena Challenge (access `evaluators`) to the signed-up users they add by username or email; only they and admins can start Battles there. Every Arena Challenge stays listed, with `can_battle` for the user asking, so its Arena Leaderboard stays public
- **Battles:** Two anonymous models translate a signed-in user's text, or answer their question; one Vote, then the reveal
- **Skill scripts:** An admin can create an Arena Challenge from a skill uploaded as a zip (`SKILL.md`, reference files and scripts; `POST /arena/challenges/from-skill`). It can let its models run the skill's scripts (`scripts_enabled`, fixed at creation; tool-calling models only). Each model may call `run_script` up to 5 times per Battle. Scripts run in the [Arena script runner](https://github.com/BuddhistAI/arena-script-runner), never on this server, from the snapshot stored when the Arena Challenge was created. The zip itself is kept in S3 as it was uploaded, under `evalai/private/arena/challenges/<id>/`. A script that fails is reported to the model; a runner that fails makes a Failed Battle
- **Completed empty responses:** A provider-confirmed completion with no visible text remains votable, with its actual usage and charge retained. It is shown as “No visible answer”; evaluators can choose “Both are poor” when appropriate. Empty answers are not sent for translation.
- **Limits:** One Open Battle per user and a Daily Battle Limit
- **Failed Battles:** When one model fails, the other model's call is cancelled by closing its connection to OpenRouter, which stops the generation for providers that support it. Tokens generated before the cancel may still be billed, and a cancel that comes before OpenRouter starts its answer takes effect only once the answer starts.
- **Arena Leaderboard:** Elo Ratings per Arena Challenge

### Leaderboards

- **Score-based Leaderboards:** Performance metrics tracking per Challenge

### Caching & Performance

- **Redis Caching:** Fast data retrieval for frequently accessed data
- **Submission Progress Cache:** Real-time status updates
- **JWKS Caching:** LRU cache for Auth0 public keys
- **Query Optimization:** Efficient database queries

## 📝 Environment Variables Reference

| Variable                  | Required | Default        | Description                      |
| ------------------------- | -------- | -------------- | -------------------------------- |
| `DATABASE_URL`          | Yes      | -              | PostgreSQL connection string     |
| `REDIS_URL`             | Yes      | -              | Redis connection URL             |
| `AUTH0_DOMAIN`          | Yes      | -              | Your Auth0 domain                |
| `AUTH0_CLIENT_ID`       | Yes      | -              | Auth0 application client ID      |
| `AUTH0_AUDIENCE`        | Yes      | -              | Auth0 API audience identifier    |
| `ALLOWED_ORIGINS`       | Yes      | localhost URLs | Comma-separated CORS origins     |
| `OPENROUTER_API_KEY`    | Yes*     | -              | OpenRouter key for Arena models  |
| `OPENROUTER_BASE_URL`   | No       | `https://openrouter.ai/api/v1` | OpenRouter API base URL |
| `OPENROUTER_APP_TITLE`  | No       | `BuddhistAI Arena` | App name shown in OpenRouter |
| `OPENROUTER_APP_URL`    | No       | -              | App URL sent as HTTP-Referer     |
| `ARENA_DAILY_BATTLE_LIMIT` | No    | `10`           | Battles per user per UTC day     |
| `AWS_ACCESS_KEY_ID`     | Yes      | -              | AWS access key for S3            |
| `AWS_SECRET_ACCESS_KEY` | Yes      | -              | AWS secret key for S3            |
| `AWS_BUCKET_NAME`       | Yes      | -              | S3 bucket name for file storage  |
| `AWS_REGION`            | Yes      | `us-east-1`  | AWS region for S3 bucket         |
| `STUDIO_LINK`           | No       | -              | Link to Pecha Studio             |
| `CLOUDFLARE_RUNNER_URL` | No       | -              | Arena script runner URL, ending in `/run` |
| `CLOUDFLARE_RUNNER_TOKEN` | No     | -              | The script runner's `RUNNER_TOKEN` |

**Note:** Without `OPENROUTER_API_KEY` the backend still starts, but the Arena's model endpoints answer 503.

## 🗄️ Database Management

### Creating Migrations

When you modify database models:

```bash
# Generate a new migration
alembic revision --autogenerate -m "Description of changes"

# Review the generated migration file in alembic/versions/

# Apply the migration
alembic upgrade head
```

### Common Migration Commands

```bash
# Check current migration version
alembic current

# View migration history
alembic history

# Upgrade to specific version
alembic upgrade <revision_id>

# Downgrade one version
alembic downgrade -1

# Downgrade to base (clear all tables)
alembic downgrade base
```

### Database Reset (Development Only)

```bash
# WARNING: This will delete all data!
alembic downgrade base
alembic upgrade head
```

## 🔍 API Documentation

### Interactive API Docs

Once the server is running, access the interactive API documentation:

- **Swagger UI:** http://localhost:8000/docs
- **ReDoc:** http://localhost:8000/redoc

### Authentication in API Docs

1. Get an Auth0 access token from your frontend application
2. Click the "Authorize" button in Swagger UI
3. Enter `Bearer <your_token>` in the Auth0Bearer field
4. Click "Authorize" to apply the token to all requests

### Key Endpoints

**Authentication & Users**

- `POST /user` - Create a new user
- `GET /user/{user_id}` - Get user details

**Challenges**

- `GET /challenges` - List all challenges
- `POST /challenge` - Create a challenge (protected)
- `GET /challenge/{challenge_id}` - Get challenge details

**Submissions**

- `POST /submission` - Submit a solution (protected)
- `GET /submission/{submission_id}` - Get submission status
- `GET /submission/{submission_id}/progress` - Get real-time progress

**Arena**

- `GET /arena/challenges` - List Arena Challenges (admins create, rename, close and delete them)
- `GET /arena/challenges/{id}/models` - An Arena Challenge's Arena Model Pool (admin; `POST` adds, `DELETE /{model_id}` removes, `GET /openrouter` lists OpenRouter's models against it)
- `GET /arena/challenges/{id}/leaderboard` - Arena Leaderboard of an Arena Challenge
- `POST /arena/battles` - Start a Battle (signed in)
- `GET /arena/battles/{id}` - Read a Battle
- `POST /arena/battles/{id}/vote` - Vote on a Battle
- `POST /arena/battles/{id}/notes` - Add a note on words selected in a response, before the Vote (`PATCH /{note_id}` updates its comment, also after the Vote; `DELETE /{note_id}` removes it before the Vote)
- `GET /arena/models/openrouter` - OpenRouter's text models, for Try prompt and a new Arena Challenge (admin; `PATCH /arena/models/{model_id}` renames an Arena Model)

**Tools**

- `POST /tools/convert-ewts-to-unicode` - Convert EWTS to Tibetan Unicode

## 🐛 Troubleshooting

### Database Connection Issues

**Problem:** "DATABASE_URL is not set"

- **Solution:** Ensure `.env` file exists with correct `DATABASE_URL`
- Verify PostgreSQL is running: `pg_isready`

**Problem:** "Connection refused to database"

- **Solution:** Check PostgreSQL service status
- Verify connection details (host, port, username, password)
- Test connection: `psql -U username -d arena_db`

### Redis Connection Issues

**Problem:** "REDIS_URL is not set"

- **Solution:** Add `REDIS_URL=redis://localhost:6379/0` to `.env`

**Problem:** "Redis connection failed"

- **Solution:** Ensure Redis server is running
- **Windows:** Check if `redis-server.exe` is running
- **macOS/Linux:** Run `redis-cli ping` (should return "PONG")

### Migration Issues

**Problem:** "alembic.util.exc.CommandError: Target database is not up to date"

- **Solution:** Run `alembic upgrade head`

**Problem:** "Table already exists"

- **Solution:** Reset migrations:
  ```bash
  alembic downgrade base
  alembic upgrade head
  ```

### Authentication Issues

**Problem:** "Invalid token"

- **Solution:** Check Auth0 configuration (domain, audience)
- Verify token is not expired
- Ensure frontend and backend use same Auth0 settings

**Problem:** "Unable to verify token"

- **Solution:** Check internet connection (needs to fetch JWKS)
- Verify `AUTH0_DOMAIN` is correct

### Import Errors

**Problem:** "ModuleNotFoundError"

- **Solution:** Ensure virtual environment is activated
- Reinstall dependencies: `pip install -r requirements.txt`

**Problem:** "ImportError: attempted relative import with no known parent package"

- **Solution:** Run from project root: `python main.py`

## 🚢 Deployment

### Environment Setup

1. **Set all environment variables** in your hosting platform
2. **Use production database** (not local PostgreSQL)
3. **Use production Redis** (managed Redis service recommended)
4. **Update ALLOWED_ORIGINS** with your frontend production URL

### Pre-deployment Checklist

- [ ] All environment variables configured
- [ ] Database migrations run: `alembic upgrade head`
- [ ] Redis connection tested and working
- [ ] S3 bucket configured with proper permissions
- [ ] Auth0 application configured with production URLs
- [ ] OpenRouter key set, with a credit limit
- [ ] CORS origins include production frontend URL

### Deployment Platforms

**Render / Railway / Heroku:**

- Set environment variables in dashboard
- Set build command: `pip install -r requirements.txt`
- Set start command: `uvicorn main:app --host 0.0.0.0 --port $PORT`

**AWS / DigitalOcean / VPS:**

- Use systemd or supervisor to manage the process
- Set up nginx as reverse proxy
- Use gunicorn with uvicorn workers:
  ```bash
  gunicorn main:app -w 4 -k uvicorn.workers.UvicornWorker --bind 0.0.0.0:8000
  ```

**Docker:**

```dockerfile
FROM python:3.10
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY . .
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
```

### Launching the Zero-shot Arena

The release that launches the zero-shot Arena deletes the template Arena
after a backup, without migrating its data (ADR 0003): its migration `f4c8e2a6d0b3` drops the template Arena's tables and renames
`arena_challenge_next` to `arena_challenge`. The backup below is the only record
of what the template Arena rated. Do the steps in this order:

1. **Back up the template Arena's tables, before migrating.** With the release's
   environment loaded (`DATABASE_URL`, AWS credentials, `S3_BUCKET_NAME`):

   ```bash
   BACKUP=template-arena-$(date -u +%Y%m%d).dump
   pg_dump "$DATABASE_URL" --format=custom --no-owner --no-privileges \
     --table=public.arena_challenge --table=public.template_v2 --table=public.battle_result \
     --table=public.elo_rating_by_template --table=public.elo_rating_by_model \
     --table=public.elo_rating_by_model_and_template --table=public.text_category \
     --table=public.model_version --table=public.translation_job \
     --table=public.translation_output --table=public.vote \
     --file="$BACKUP"
   pg_restore --list "$BACKUP" | grep "TABLE DATA"   # expect all 11 tables
   aws s3 cp "$BACKUP" "s3://$S3_BUCKET_NAME/evalai/private/backups/$BACKUP"
   ```

   Keep the file under `evalai/private/backups/` in the Arena's S3 bucket (never
   under `evalai/public/`, which the bucket serves to anyone). It must run before
   the migration: afterwards `arena_challenge` is the new Arena Challenge table.
2. **Migrate before starting the new code:** `alembic upgrade head`.
3. **Deploy and start the backend**, then the frontend (the Arena is at `/arena`).

To read the backup later, restore it into a scratch database:
`createdb template_arena_backup && pg_restore --no-owner --section=pre-data --section=data -d template_arena_backup template-arena-YYYYMMDD.dump`
(the sections leave out the foreign keys to `user`, which is not in the dump).
`alembic downgrade e2a7c5f9b3d1` brings the template Arena's tables back empty;
it does not restore their rows.

### Database Backups

Regular backups are crucial:

```bash
# Backup PostgreSQL database
pg_dump -U username arena_db > backup_$(date +%Y%m%d).sql

# Restore from backup
psql -U username arena_db < backup_20250101.sql
```

## 🧪 Testing

### Automated tests

The pytest suite in `tests/` calls the API through FastAPI's test client against a
real Postgres database. `TEST_DATABASE_URL` must point at a disposable database whose
name contains `test`: the suite drops and recreates its `public` schema from the models
and empties every table after each test. Object storage and the challenge repo host are
replaced by the in-memory fakes in `ports/`.

```bash
pip install -r requirements-dev.txt
createdb arena_test_01   # once
TEST_DATABASE_URL=postgresql://user:password@localhost:5432/arena_test_01 python -m pytest
```

Fixtures (see `tests/conftest.py`): `client`, `db`, `storage`, `repo_host`, `make_user`,
`headers_for`, `admin_headers`, `user_headers`.

### Manual testing

Run the application in development mode and test endpoints:

```bash
# Start server
python main.py

# Test root endpoint
curl http://localhost:8000/

# Test with httpie (install: pip install httpie)
http http://localhost:8000/challenges
```

## 📚 Additional Resources

### How to Get API Keys

**OpenRouter:**

1. Sign up at https://openrouter.ai
2. Create an API key under Keys
3. Set a credit limit on the key: it is the real cap on the Arena's spending

**AWS S3:**

1. Create AWS account
2. Create IAM user with S3 permissions
3. Generate access keys
4. Create S3 bucket in desired region

## 🤝 Contributing

1. Create a new branch for your feature
2. Make your changes
3. Run migrations if models changed: `alembic revision --autogenerate`
4. Test all endpoints
5. Submit a pull request

## 🆘 Support

For issues and questions:

- Check the troubleshooting section above
- Review API documentation at `/docs`
- Check FastAPI logs for detailed error messages
- Verify all environment variables are set correctly

---

**Note:** This backend requires a PostgreSQL database and Redis server. For frontend setup instructions, see `https://github.com/OpenPecha/openpecha_evalai_frontend/README.md`.
