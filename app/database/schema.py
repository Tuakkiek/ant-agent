"""Existing idempotent PostgreSQL schema initialization and additive upgrades."""
WORKER_LOCK = 40842301
LOCK = WORKER_LOCK


def initialize_schema(c):
    c.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK+1,))
    c.execute("""
      CREATE TABLE IF NOT EXISTS ant_ai_jobs (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        admin_id text NOT NULL, chat_id text NOT NULL, message_id text NOT NULL,
        input_text text, answer text, kind text NOT NULL DEFAULT 'chat',
        state text NOT NULL DEFAULT 'queued' CHECK(state IN
            ('queued','running','ready','delivering','done','uncertain')),
        attempts integer NOT NULL DEFAULT 0,
        created_at timestamptz NOT NULL DEFAULT now(),
        due_at timestamptz NOT NULL DEFAULT now(),
        finished_at timestamptz,
        error_code text,
        request_id text, model text, prompt_tokens integer, completion_tokens integer,
        cost numeric, UNIQUE(chat_id,message_id)
      )""")
    c.execute("ALTER TABLE ant_ai_jobs ADD COLUMN IF NOT EXISTS photo_url text")
    c.execute("ALTER TABLE ant_ai_jobs ADD COLUMN IF NOT EXISTS image_group_id bigint")
    c.execute("""CREATE TABLE IF NOT EXISTS ant_ai_image_groups (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        admin_id text NOT NULL, chat_id text NOT NULL, album_id text,
        context_text text NOT NULL DEFAULT '', due_at timestamptz NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(), state text NOT NULL DEFAULT 'open'
      )""")
    c.execute("ALTER TABLE ant_ai_image_groups DROP CONSTRAINT IF EXISTS ant_ai_image_groups_admin_id_chat_id_album_id_key")
    c.execute("""CREATE UNIQUE INDEX IF NOT EXISTS ant_ai_image_groups_open_key
                 ON ant_ai_image_groups(admin_id,chat_id,album_id) WHERE state='open'""")
    c.execute("""CREATE TABLE IF NOT EXISTS ant_ai_image_members (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        group_id bigint NOT NULL REFERENCES ant_ai_image_groups(id) ON DELETE CASCADE,
        message_id text NOT NULL, photo_url text NOT NULL,
        UNIQUE(group_id, message_id)
      )""")
    c.execute("CREATE INDEX IF NOT EXISTS ant_ai_image_groups_due_idx ON ant_ai_image_groups(state,due_at)")
    c.execute("""CREATE INDEX IF NOT EXISTS ant_ai_head_idx ON ant_ai_jobs(admin_id,id)
                 WHERE state IN ('queued','running','ready','delivering')""")
    c.execute("""CREATE INDEX IF NOT EXISTS ant_ai_chat_idx ON ant_ai_jobs(admin_id,chat_id,id DESC)
                 WHERE state='done' AND kind='chat'""")
    c.execute("""CREATE TABLE IF NOT EXISTS ant_ai_calls(
                 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                 admin_id text NOT NULL, job_id bigint NOT NULL,
                 created_at timestamptz NOT NULL DEFAULT now())""")
    c.execute("CREATE INDEX IF NOT EXISTS ant_ai_calls_recent_idx ON ant_ai_calls(admin_id,created_at)")
    c.execute("""CREATE TABLE IF NOT EXISTS ant_ai_limits(
                 admin_id text PRIMARY KEY)""")
    c.execute("""CREATE TABLE IF NOT EXISTS ant_ai_usage(
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, job_id bigint NOT NULL,
      admin_id text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
      request_id text, model text, prompt_tokens integer, completion_tokens integer,
      cost numeric, web_search_requests integer NOT NULL DEFAULT 0)""")
    c.execute("CREATE INDEX IF NOT EXISTS ant_ai_usage_recent_idx ON ant_ai_usage(admin_id,created_at)")
    # Additive migration: old costs remain explicitly OpenRouter USD.
    for table in ("ant_ai_jobs", "ant_ai_usage"):
        c.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS provider text DEFAULT 'openrouter'")
        c.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS cost_unit text DEFAULT 'USD'")
    for column, definition in (("status", "text DEFAULT 'success'"), ("error_code", "text"),
                               ("fallback_reason", "text"), ("purpose", "text DEFAULT 'completion'")):
        c.execute(f"ALTER TABLE ant_ai_usage ADD COLUMN IF NOT EXISTS {column} {definition}")
