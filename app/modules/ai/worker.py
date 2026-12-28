"""Durable FIFO worker. No website writes and no Gmail or Dot dependency."""
from threading import Event, Thread
import time

from app.common.exceptions import AIError
from app.modules.ai.schema import Answer

from app.core.logging import LOG
ERRORS = {
    "tavily_not_configured":"Chưa cấu hình TAVILY_API_KEY để tìm kiếm Internet.",
    "timeout":"GWAI phản hồi quá thời gian chờ. Anh thử lại sau.",
    "not_configured":"Chưa cấu hình GWAI_API_KEY.",
    "401":"ANT chưa xác thực được GWAI. Hãy kiểm tra trạng thái API key trên Northflank.",
    "402":"GWAI từ chối yêu cầu vì hạn mức hoặc số dư. Anh kiểm tra tài khoản và giới hạn key.",
    "403":"GWAI từ chối quyền truy cập model hoặc API.",
    "404":"GWAI chưa tìm thấy model hoặc endpoint phù hợp. Kiểm tra GWAI_MODEL và quyền sử dụng.",
    "incomplete":"Kết quả AI chưa hoàn chỉnh. Anh gửi yêu cầu hẹp hơn hoặc kiểm tra giới hạn token.",
    "job_budget":"ANT đã đạt giới hạn số lần gọi AI cho tác vụ này.",
    "tool_limit":"ANT chưa hoàn thành tác vụ trong giới hạn vòng gọi công cụ.",
    "image_host":"ANT chưa được phép lấy ảnh từ máy chủ này. Kiểm tra ANT_ALLOWED_IMAGE_HOSTS và log tên host.",
    "image_url":"Đường dẫn ảnh không hợp lệ.",
    "image_download":"ANT không tải được ảnh hoặc ảnh đã hết hạn. Anh gửi lại ảnh.",
    "image_size":"Ảnh vượt giới hạn dung lượng.",
    "image_format":"Định dạng hoặc kích thước ảnh không hỗ trợ.",
    "vision_disabled":"Vision đang tắt. Kiểm tra ANT_VISION_ENABLED.",
    "vision_invalid":"ANT chưa nhận được kết quả nhận diện ảnh hợp lệ.",
    "429":"GWAI đang giới hạn tốc độ. Anh thử lại sau.",
    "network":"ANT chưa nhận được phản hồi từ GWAI. Anh thử lại sau.",
    "budget":"ANT đã đạt giới hạn số lần gọi AI trong 24 giờ. Kiểm tra cấu hình và chi phí.",
    "attempts":"ANT đã hết số lần thử cho yêu cầu này. Anh có thể nhắn lại.",
}


def chunks(text, length=900):
    # Bound UTF-16 size even for emoji. Preserve words and newlines where possible.
    out = []
    while text:
        if len(text)<=length:
            out.append(text)
            break
        pos=max(text.rfind("\n",0,length+1),text.rfind(" ",0,length+1))
        pos=pos+1 if pos>length//2 else length
        out.append(text[:pos])
        text=text[pos:]
    return out


class Worker:
    def __init__(self, store, client, push, interval=1):
        self.store, self.client, self.push = store, client, push
        self.cfg = store.cfg
        self.interval = interval
        self.stop, self.wake = Event(), Event()
        self.last_heartbeat = time.monotonic()
        self.next_clean = 0
        self.thread = Thread(target=self.run, name="ant-ai", daemon=True)

    def notice(self,c,row,code,text=None):
        self.store.save_answer(c,row,Answer(text or ERRORS.get(code,
                         "ANT chưa nhận được câu trả lời hợp lệ từ GWAI. Anh thử lại sau.")),
                         kind="notice",error=code)

    def generate(self,c,row):
        if row["kind"]=="reset":
            self.store.reset(c,row)
            return
        if row["kind"]=="oversize":
            self.notice(c,row,"oversize","Tin nhắn quá dài hoặc chứa ký tự không hỗ trợ. Anh chia nhỏ thành các phần dưới 6.000 ký tự.")
            return
        count = self.store.start_call(c,row)
        if count == 0:
            # The image debounce window moved after head() read this job.
            return
        if count is None:
            self.notice(c,row,"attempts" if row["attempts"]>=self.cfg.attempts else "budget")
            return
        try:
            history = self.store.history(c,row)
            image_urls = None
            if row.get("kind") == "vision_album" and row.get("image_group_id"):
                grouped = self.store.image_group(c,row)
                if not grouped:
                    self.notice(c,row,"image_download")
                    return
                group, members = grouped
                image_urls = [member["photo_url"] for member in members]
                row["input_text"] = group["context_text"] or row.get("input_text") or "Nhận diện toàn bộ album"
            def reserve():
                self.last_heartbeat=time.monotonic()
                return self.store.reserve_extra(c,row)
            def observe(meta):
                self.last_heartbeat=time.monotonic()
                self.store.record_usage(c,row,meta)
                LOG.info("ANT AI job=%s provider=%s model=%s input_tokens=%s output_tokens=%s cost=%s unit=%s status=%s error=%s fallback=%s purpose=%s searches=%s",
                         row["id"],meta.get("provider"),meta["model"],meta["prompt_tokens"],meta["completion_tokens"],
                         meta["cost"],meta.get("cost_unit"),meta.get("status"),meta.get("error_code"),
                         meta.get("fallback_reason"),meta.get("purpose", "completion"),meta["web_search_requests"])
            options = {}
            if getattr(self.client, 'supports_progress', False) is True and self.cfg.search_progress:
                sent = set()
                def progress(stage):
                    self.last_heartbeat = time.monotonic()
                    labels = {'searching': 'ANT đang tìm kiếm thông tin trên Internet…',
                              'reading': 'ANT đang đọc và đối chiếu các nguồn…',
                              'synthesizing': 'ANT đang tổng hợp kết quả và nguồn tham khảo…',
                              'search_failed': 'ANT chưa lấy được đủ dữ liệu tìm kiếm; đang xử lý kết quả hiện có…'}
                    LOG.info('ANT search job=%s stage=%s', row['id'], stage)
                    if stage in labels and stage not in sent:
                        sent.add(stage)
                        try:
                            self.push(self.cfg.admin, labels[stage])
                        except Exception:
                            LOG.warning('ANT search progress delivery failed job=%s', row['id'])
                options['progress'] = progress
            result = self.client.chat(history,row["input_text"],photo_url=row.get("photo_url"),
                                      photo_urls=image_urls, reserve=reserve,observe=observe, **options)
        except AIError as exc:
            LOG.warning("ANT AI job=%s code=%s attempt=%s",row["id"],exc.code,count)
            if exc.retry and count<self.cfg.attempts and exc.delay<=120:
                self.store.retry(c,row,max(2**count,exc.delay),exc.code)
            else:
                self.notice(c,row,exc.code)
            return
        self.store.save_answer(c,row,result)
        LOG.info("ANT AI job=%s generated",row["id"])

    def deliver(self,c,row):
        if not self.store.start_delivery(c,row):
            return
        try:
            pieces=chunks(row["answer"])
            for i,part in enumerate(pieces,1):
                self.last_heartbeat=time.monotonic()
                payload = part if len(pieces)==1 else f"({i}/{len(pieces)})\n"+part
                confirmation=self.push(self.cfg.admin,payload)
                if not isinstance(confirmation,dict) or confirmation.get("ok") is not True:
                    raise RuntimeError("Zalo did not confirm")
        except Exception:
            self.store.finish_delivery(c,row,False)
            LOG.error("ANT job=%s Zalo delivery uncertain; no automatic resend",row["id"])
            return
        self.store.finish_delivery(c,row,True)
        LOG.info("ANT job=%s delivered",row["id"])

    def tick(self):
        self.last_heartbeat=time.monotonic()
        with self.store.worker_connection() as c:
            if c is None:
                return
            self.store.recover(c)
            if time.monotonic()>=self.next_clean:
                self.store.clean(c)
                self.next_clean=time.monotonic()+600
            row=self.store.head(c)
            if not row:
                return
            if row["state"]=="queued":
                self.generate(c,row)
            elif row["state"]=="ready":
                self.deliver(c,row)
        self.last_heartbeat=time.monotonic()

    def run(self):
        LOG.info("ANT AI worker started (GWAI Hydrogen + Tavily)")
        try:
            while not self.stop.is_set():
                try:
                    self.tick()
                except Exception as exc:
                    LOG.warning("ANT worker issue: %s", type(exc).__name__)
                self.wake.wait(self.interval)
                self.wake.clear()
        finally:
            self.client.close()
