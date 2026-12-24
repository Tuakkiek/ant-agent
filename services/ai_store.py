"""Persistent inbox/outbox. Legacy Gmail tables are left untouched."""
from contextlib import contextmanager
import psycopg
from psycopg.rows import dict_row

LOCK = 40842301


class QueueFull(Exception):
    pass


class Store:
    def __init__(self, settings):
        self.cfg = settings

    def connect(self, autocommit=False):
        return psycopg.connect(self.cfg.database, autocommit=autocommit, row_factory=dict_row,
                               connect_timeout=5, application_name="ant_openrouter",
                               options="-c statement_timeout=10000 -c lock_timeout=4000 -c search_path=public")

    def init(self):
        with self.connect() as c:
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

    def reserve_extra(self,c,row):
        # Same advisory-locked worker, every HTTP request counts, including nested research.
        with c.transaction():
            used=c.execute("""SELECT count(*) AS n FROM ant_ai_calls
                WHERE admin_id=%s AND created_at>=now()-interval '24 hours'""",(self.cfg.admin,)).fetchone()["n"]
            if used>=self.cfg.daily_calls:
                return False
            c.execute("INSERT INTO ant_ai_calls(admin_id,job_id) VALUES(%s,%s)",(self.cfg.admin,row["id"]))
            return True

    def record_usage(self,c,row,data):
        c.execute("""INSERT INTO ant_ai_usage(job_id,admin_id,request_id,model,prompt_tokens,
                  completion_tokens,cost,web_search_requests,provider,cost_unit,status,error_code,fallback_reason,purpose)
                  VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                  (row["id"],self.cfg.admin,data["request_id"],data["model"],data["prompt_tokens"],
                   data["completion_tokens"],data["cost"],data["web_search_requests"],
                   data.get("provider", "openrouter"),data.get("cost_unit", "USD"),
                   data.get("status", "success"),data.get("error_code"),data.get("fallback_reason"),
                   data.get("purpose", "completion")))

    def enqueue_image(self, chat, message, body, photo_url, album_id=None):
        """Persist one image into a rolling, chat-scoped group. The group job is delayed."""
        album_id = album_id or None
        with self.connect() as c:
            c.execute("INSERT INTO ant_ai_limits(admin_id) VALUES(%s) ON CONFLICT DO NOTHING", (self.cfg.admin,))
            c.execute("SELECT admin_id FROM ant_ai_limits WHERE admin_id=%s FOR UPDATE", (self.cfg.admin,))
            now_wait = self.cfg.vision_group_wait
            if c.execute("""SELECT 1 FROM ant_ai_image_members m
                JOIN ant_ai_image_groups g ON g.id=m.group_id
                WHERE g.admin_id=%s AND g.chat_id=%s AND m.message_id=%s LIMIT 1""",
                (self.cfg.admin,chat,message)).fetchone():
                return False
            if album_id:
                group = c.execute("""SELECT * FROM ant_ai_image_groups WHERE admin_id=%s AND chat_id=%s
                    AND album_id=%s AND state='open' FOR UPDATE""", (self.cfg.admin,chat,album_id)).fetchone()
            else:
                group = c.execute("""SELECT * FROM ant_ai_image_groups WHERE admin_id=%s AND chat_id=%s
                    AND album_id IS NULL AND state='open' AND due_at>=now()
                    ORDER BY id DESC LIMIT 1 FOR UPDATE""", (self.cfg.admin,chat)).fetchone()
            if group:
                group_id = group["id"]
                c.execute("""UPDATE ant_ai_image_groups SET due_at=now()+(%s*interval '1 second'),
                    context_text=CASE WHEN %s<>'' THEN concat_ws(E'\\n',context_text,%s::text) ELSE context_text END
                    WHERE id=%s""", (now_wait,body,body,group_id))
            else:
                pending = c.execute("""SELECT count(*) AS n FROM ant_ai_jobs WHERE admin_id=%s
                    AND state IN ('queued','running','ready','delivering')""", (self.cfg.admin,)).fetchone()["n"]
                if pending >= self.cfg.max_pending:
                    raise QueueFull()
                group = c.execute("""INSERT INTO ant_ai_image_groups(admin_id,chat_id,album_id,context_text,due_at)
                    VALUES(%s,%s,%s,%s,now()+(%s*interval '1 second')) RETURNING id""",
                    (self.cfg.admin,chat,album_id,body or '',now_wait)).fetchone()
                group_id = group["id"]
                c.execute("""INSERT INTO ant_ai_jobs(admin_id,chat_id,message_id,input_text,kind,image_group_id,due_at)
                    VALUES(%s,%s,%s,%s,'vision_album',%s,now()+(%s*interval '1 second'))""",
                    (self.cfg.admin,chat,"album:"+str(group_id),body or '',group_id,now_wait))
            added = c.execute("""INSERT INTO ant_ai_image_members(group_id,message_id,photo_url)
                VALUES(%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id""", (group_id,message,photo_url)).fetchone()
            if added:
                c.execute("UPDATE ant_ai_jobs SET due_at=now()+(%s*interval '1 second') WHERE image_group_id=%s", (now_wait,group_id))
            return bool(added)

    def attach_image_context(self, chat, body):
        if not body:
            return False
        with self.connect() as c:
            c.execute("SELECT admin_id FROM ant_ai_limits WHERE admin_id=%s FOR UPDATE", (self.cfg.admin,))
            group = c.execute("""SELECT id FROM ant_ai_image_groups WHERE admin_id=%s AND chat_id=%s
                AND state='open' AND due_at>=now() ORDER BY id DESC LIMIT 1 FOR UPDATE""", (self.cfg.admin,chat)).fetchone()
            if not group:
                return False
            c.execute("""UPDATE ant_ai_image_groups SET context_text=concat_ws(E'\\n',context_text,%s::text)
                WHERE id=%s""", (body,group["id"]))
            c.execute("UPDATE ant_ai_jobs SET input_text=concat_ws(E'\\n',input_text,%s::text) WHERE image_group_id=%s",
                      (body,group["id"]))
            return True

    def image_group(self,c,row):
        group = c.execute("""SELECT * FROM ant_ai_image_groups WHERE id=%s AND admin_id=%s
                             AND chat_id=%s AND state IN ('open','processing')""",
                          (row["image_group_id"],self.cfg.admin,row["chat_id"])).fetchone()
        if not group:
            return None
        members = c.execute("SELECT message_id,photo_url FROM ant_ai_image_members WHERE group_id=%s ORDER BY id", (group["id"],)).fetchall()
        return group, members

    def close_image_group(self,c,row):
        if not row.get("image_group_id"):
            return
        c.execute("UPDATE ant_ai_image_groups SET state='closed',context_text='' WHERE id=%s", (row["image_group_id"],))
        # Keep message IDs for webhook deduplication, but discard signed image URLs.
        c.execute("UPDATE ant_ai_image_members SET photo_url='' WHERE group_id=%s", (row["image_group_id"],))

    def enqueue(self, chat, message, body, photo_url=None):
        with self.connect() as c:
            # Serialize admission for the same administrator even across overlapping deployments.
            c.execute("INSERT INTO ant_ai_limits(admin_id) VALUES(%s) ON CONFLICT DO NOTHING", (self.cfg.admin,))
            c.execute("SELECT admin_id FROM ant_ai_limits WHERE admin_id=%s FOR UPDATE", (self.cfg.admin,))
            if c.execute("SELECT id FROM ant_ai_jobs WHERE chat_id=%s AND message_id=%s",
                         (chat,message)).fetchone():
                return False
            # Avoid replaying a recent webhook already accepted by the old Gmail pipeline.
            if c.execute("SELECT to_regclass('ant_jobs') AS old").fetchone()["old"]:
                if c.execute("SELECT 1 FROM ant_jobs WHERE chat_id=%s AND message_id=%s",
                             (chat,message)).fetchone():
                    return False
            count = c.execute("""SELECT count(*) AS n FROM ant_ai_jobs WHERE admin_id=%s
                                  AND state IN ('queued','running','ready','delivering')""",
                              (self.cfg.admin,)).fetchone()["n"]
            if count >= self.cfg.max_pending:
                raise QueueFull()
            kind = "reset" if not photo_url and body.casefold() == "/reset" else "chat"
            if len(body)>6000 or "\x00" in body or any(0xD800 <= ord(ch) <= 0xDFFF for ch in body):
                kind, body, photo_url = "oversize", None, None
            return bool(c.execute("""INSERT INTO ant_ai_jobs(admin_id,chat_id,message_id,input_text,kind,photo_url)
                         VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
                         (self.cfg.admin,chat,message,body,kind,photo_url)).fetchone())

    @contextmanager
    def worker_connection(self):
        # Session-level advisory lock; one worker per database, including rolling deploys.
        with self.connect(autocommit=True) as c:
            if not c.execute("SELECT pg_try_advisory_lock(%s) AS locked", (LOCK,)).fetchone()["locked"]:
                yield None
                return
            # Connection close releases the lock even after an exception.
            try:
                yield c
            finally:
                if not c.closed:
                    c.execute("SELECT pg_advisory_unlock(%s)", (LOCK,))

    def ping(self):
        with self.connect() as c:
            c.execute("SELECT id FROM ant_ai_jobs LIMIT 0")

    def clean(self,c):
        with c.transaction():
            c.execute("""UPDATE ant_ai_jobs SET input_text=NULL,answer=NULL,photo_url=NULL
                         WHERE admin_id=%s AND finished_at<now()-(%s*interval '1 day')
                           AND (input_text IS NOT NULL OR answer IS NOT NULL)""",
                      (self.cfg.admin,self.cfg.retention_days))
            c.execute("""DELETE FROM ant_ai_jobs WHERE admin_id=%s AND finished_at<now()-interval '30 days'""",
                      (self.cfg.admin,))
            c.execute("DELETE FROM ant_ai_calls WHERE created_at<now()-interval '30 days'")
            c.execute("DELETE FROM ant_ai_usage WHERE created_at<now()-interval '30 days'")
            c.execute("""DELETE FROM ant_ai_image_groups WHERE admin_id=%s
                         AND created_at<now()-interval '30 days'""", (self.cfg.admin,))

    def recover(self,c):
        # Any previous owner must have released the lock. AI calls can be retried
        # (bounded, may cost twice); external Zalo sends with unknown result cannot.
        c.execute("""UPDATE ant_ai_jobs SET state='uncertain', finished_at=now(),
                     error_code='interrupted_zalo' WHERE admin_id=%s AND state='delivering'""",
                  (self.cfg.admin,))
        c.execute("""UPDATE ant_ai_jobs SET state='queued', due_at=now()
                     WHERE admin_id=%s AND state='running'""",(self.cfg.admin,))

    def head(self,c):
        row = c.execute("""SELECT *, due_at<=now() AS due FROM ant_ai_jobs
                     WHERE admin_id=%s AND state IN ('queued','ready')
                     ORDER BY id LIMIT 1""",(self.cfg.admin,)).fetchone()
        return row if row and row["due"] else None

    def start_call(self,c,row):
        # Every attempt consumes one permit before any request leaves the process.
        with c.transaction():
            # Serialize the claim with image admission and caption attachment.
            # A new image may have extended due_at after head() read the job.
            c.execute("SELECT admin_id FROM ant_ai_limits WHERE admin_id=%s FOR UPDATE", (self.cfg.admin,))
            used = c.execute("""SELECT count(*) AS n FROM ant_ai_calls
                              WHERE admin_id=%s AND created_at>=now()-interval '24 hours'""",
                             (self.cfg.admin,)).fetchone()["n"]
            if row["attempts"]>=self.cfg.attempts or used>=self.cfg.daily_calls:
                return None
            booked = c.execute("""UPDATE ant_ai_jobs SET attempts=attempts+1,state='running'
                              WHERE id=%s AND state='queued' AND due_at<=now() RETURNING attempts""",(row["id"],)).fetchone()
            if not booked:
                return 0
            if row.get("image_group_id"):
                c.execute("UPDATE ant_ai_image_groups SET state='processing' WHERE id=%s", (row["image_group_id"],))
            c.execute("INSERT INTO ant_ai_calls(admin_id,job_id) VALUES(%s,%s)",(self.cfg.admin,row["id"]))
            return booked["attempts"]

    def history(self,c,row):
        # Recent successful visible turns in the same private/group conversation.
        rows = c.execute("""SELECT input_text,answer FROM ant_ai_jobs
                  WHERE admin_id=%s AND chat_id=%s AND id<%s AND state='done' AND kind='chat'
                  AND input_text IS NOT NULL AND answer IS NOT NULL
                  AND finished_at>=now()-(%s*interval '1 day')
                  ORDER BY id DESC LIMIT %s""",
                 (self.cfg.admin,row["chat_id"],row["id"],self.cfg.retention_days,self.cfg.history_turns)).fetchall()
        blocks, budget = [], self.cfg.history_chars
        for item in rows:
            n = len(item["input_text"])+len(item["answer"])
            if n>budget:
                break
            blocks.append([{"role":"user","content":item["input_text"]},
                           {"role":"assistant","content":item["answer"]}])
            budget -= n
        return [message for block in reversed(blocks) for message in block]

    def reset(self,c,row):
        with c.transaction():
            c.execute("""UPDATE ant_ai_jobs SET input_text=NULL,answer=NULL,photo_url=NULL
                         WHERE admin_id=%s AND chat_id=%s AND id<%s""",
                      (self.cfg.admin,row["chat_id"],row["id"]))
            c.execute("""UPDATE ant_ai_jobs SET state='ready',answer=%s,kind='reset'
                         WHERE id=%s AND state='queued'""",
                      ("ANT đã xóa ngữ cảnh chat này. Anh có thể bắt đầu câu chuyện mới.",row["id"]))

    def save_answer(self,c,row,answer,kind="chat",error=None):
        with c.transaction():
            result = c.execute("""UPDATE ant_ai_jobs SET state='ready',answer=%s,kind=%s,error_code=%s,photo_url=NULL,
                      request_id=%s,model=%s,prompt_tokens=%s,completion_tokens=%s,cost=%s,
                      provider=%s,cost_unit=%s,due_at=now()
                      WHERE id=%s AND state IN ('running','queued') RETURNING id""",
                     (answer.text,kind,error,answer.request_id,answer.model,answer.prompt_tokens,
                      answer.completion_tokens,answer.cost,answer.provider,answer.cost_unit,row["id"])).fetchone()
            if not result:
                raise RuntimeError("save conflict")
            self.close_image_group(c,row)

    def retry(self,c,row,delay,error):
        c.execute("""UPDATE ant_ai_jobs SET state='queued',due_at=now()+%s*interval '1 second',error_code=%s
                  WHERE id=%s AND state='running'""",(delay,error,row["id"]))

    def start_delivery(self,c,row):
        return bool(c.execute("""UPDATE ant_ai_jobs SET state='delivering' WHERE id=%s
                  AND state='ready' RETURNING id""",(row["id"],)).fetchone())

    def finish_delivery(self,c,row,ok):
        c.execute("""UPDATE ant_ai_jobs SET state=%s,finished_at=now(),
                   error_code=CASE WHEN %s THEN error_code ELSE 'zalo_uncertain' END
                   WHERE id=%s AND state='delivering'""",
                  ("done" if ok else "uncertain",ok,row["id"]))
