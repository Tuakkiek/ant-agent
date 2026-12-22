"""Dữ liệu điều phối ANT. Không ghi nội dung tin nhắn, email hoặc token vào DB."""
import os

import psycopg


class Store:
    def __init__(self, dsn):
        self._dsn = dsn.strip()
        if not self._dsn.startswith(("postgres://", "postgresql://")):
            raise RuntimeError("Cần DATABASE_URL hoặc POSTGRES_URI kiểu PostgreSQL.")

    @classmethod
    def from_env(cls):
        return cls(os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URI") or "")

    def db(self):
        # Mỗi thao tác ngắn là một giao dịch. Không giữ kết nối khi gọi Google/Zalo.
        return psycopg.connect(self._dsn, connect_timeout=5, application_name="ant_chat",
                               options="-c statement_timeout=10000 -c lock_timeout=4000 -c search_path=public")

    def init(self):
        with self.db() as c:
            c.execute("SELECT pg_advisory_xact_lock(40842201)")
            c.execute("""
                CREATE TABLE IF NOT EXISTS ant_jobs (
                    chat_id text NOT NULL,
                    message_id text NOT NULL,
                    mode text NOT NULL CHECK (mode IN ('preview','send')),
                    address text NOT NULL,
                    admin_id text NOT NULL,
                    created_at timestamptz NOT NULL DEFAULT now(),
                    due_at timestamptz NOT NULL DEFAULT now(),
                    state text NOT NULL DEFAULT 'sending'
                        CHECK (state IN ('sending','watching','uncertain')),
                    sent_id text UNIQUE,
                    thread_id text,
                    PRIMARY KEY (chat_id, message_id)
                )""")
            c.execute("""CREATE INDEX IF NOT EXISTS ant_jobs_due_idx ON ant_jobs
                         (mode, due_at) WHERE state='watching'""")
            c.execute("""
                CREATE TABLE IF NOT EXISTS ant_deliveries (
                    gmail_id text NOT NULL,
                    part integer NOT NULL CHECK (part >= 0),
                    state text NOT NULL CHECK (state IN ('pending','ok')),
                    created_at timestamptz NOT NULL DEFAULT now(),
                    PRIMARY KEY (gmail_id, part)
                )""")

    def ping(self):
        with self.db() as c:
            c.execute("SELECT 1 FROM ant_jobs LIMIT 0")
            c.execute("SELECT 1 FROM ant_deliveries LIMIT 0")

    def reserve(self, key, mode, address, admin):
        with self.db() as c:
            return c.execute("""
                INSERT INTO ant_jobs (chat_id,message_id,mode,address,admin_id)
                VALUES (%s,%s,%s,%s,%s)
                ON CONFLICT (chat_id,message_id) DO NOTHING
                RETURNING 1""", (*key, mode, address, admin)).fetchone() is not None

    def uncertain(self, key):
        with self.db() as c:
            c.execute("""UPDATE ant_jobs SET state='uncertain'
                         WHERE chat_id=%s AND message_id=%s AND state='sending'""", key)

    def track(self, key, result):
        sent, tid = result.get("id"), result.get("threadId")
        if not sent or not tid:
            raise ValueError("Thiếu Gmail id hoặc threadId.")
        with self.db() as c:
            row = c.execute("""UPDATE ant_jobs
                    SET sent_id=%s, thread_id=%s, state='watching', due_at=now()
                    WHERE chat_id=%s AND message_id=%s AND (sent_id IS NULL OR sent_id=%s)
                    RETURNING 1""", (sent, tid, *key, sent)).fetchone()
            if not row:
                raise RuntimeError("Không có nhiệm vụ tương ứng.")

    def clean(self):
        with self.db() as c:
            c.execute("DELETE FROM ant_jobs WHERE created_at < now() - interval '24 hours'")
            c.execute("DELETE FROM ant_deliveries WHERE created_at < now() - interval '48 hours'")

    def latest(self, mode, address, admin):
        # Dùng lại các mã Gmail mà Phase 4 đã có. Một ADMIN nói chuyện với một Dot.
        with self.db() as c:
            return c.execute("""
                SELECT sent_id,thread_id FROM ant_jobs
                WHERE mode=%s AND address=%s AND admin_id=%s AND state='watching'
                  AND created_at>=now()-interval '24 hours'
                ORDER BY created_at DESC, message_id DESC LIMIT 1""",
                (mode,address,admin)).fetchone()

    def sent_ids(self, mode, address, admin, tid):
        with self.db() as c:
            rows = c.execute("""
                SELECT sent_id FROM ant_jobs WHERE mode=%s AND address=%s AND admin_id=%s
                AND state='watching' AND thread_id=%s AND created_at>=now()-interval '24 hours'
                """,(mode,address,admin,tid)).fetchall()
            return {row[0] for row in rows}

    def claim(self, mode, address, admin):
        # Sau khi worker dừng đột ngột, worker mới có thể tiếp tục sau tối đa 2 phút.
        with self.db() as c:
            return c.execute("""
                WITH next_job AS (
                    SELECT sent_id FROM ant_jobs
                    WHERE state='watching' AND mode=%s AND address=%s AND admin_id=%s
                      AND due_at<=now() AND created_at>=now()-interval '24 hours'
                      AND NOT EXISTS (
                          SELECT 1 FROM ant_jobs newer
                          WHERE newer.thread_id=ant_jobs.thread_id AND newer.state='watching'
                            AND newer.address=ant_jobs.address AND newer.admin_id=ant_jobs.admin_id
                            AND newer.mode=ant_jobs.mode
                            AND (newer.created_at,newer.message_id)>(ant_jobs.created_at,ant_jobs.message_id))
                    ORDER BY due_at, created_at LIMIT 1 FOR UPDATE SKIP LOCKED
                )
                UPDATE ant_jobs j SET due_at=now()+interval '2 minutes'
                FROM next_job q WHERE q.sent_id=j.sent_id
                RETURNING j.sent_id,j.thread_id""", (mode, address, admin)).fetchone()

    def schedule(self, sent, seconds):
        with self.db() as c:
            c.execute("""UPDATE ant_jobs SET due_at=now()+
                         (CASE WHEN %s=5 AND created_at<now()-interval '2 minutes' THEN 30 ELSE %s END)
                         *interval '1 second'
                         WHERE sent_id=%s""", (seconds,seconds,sent))

    def done(self, mid):
        with self.db() as c:
            return c.execute("""SELECT 1 FROM ant_deliveries
                    WHERE gmail_id=%s AND part=0 AND state='ok'""", (mid,)).fetchone() is not None

    def reserve_part(self, mid, part):
        with self.db() as c:
            inserted = c.execute("""INSERT INTO ant_deliveries(gmail_id,part,state)
                  VALUES(%s,%s,'pending') ON CONFLICT DO NOTHING RETURNING 1""",
                                 (mid, part)).fetchone()
            if inserted:
                return "new"
            row = c.execute("""SELECT state FROM ant_deliveries
                               WHERE gmail_id=%s AND part=%s""", (mid, part)).fetchone()
            return row[0] if row else "pending"

    def mark_ok(self, mid, part):
        with self.db() as c:
            c.execute("""INSERT INTO ant_deliveries(gmail_id,part,state)
                         VALUES (%s,%s,'ok') ON CONFLICT (gmail_id,part)
                         DO UPDATE SET state='ok'""", (mid, part))
