"""Application exceptions shared across modules and integrations."""


class AIError(Exception):
    def __init__(self, code, retry=False, delay=0):
        super().__init__(code)
        self.code, self.retry, self.delay = code, retry, delay


class QueueFull(Exception):
    pass


class MediaError(Exception):
    pass
