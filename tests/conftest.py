import contextlib


class FakeClient:
    """Stands in for osviz.client.OpenStackClient: hands backends a fake SDK connection."""

    def __init__(self, conn=None):
        self.conn = conn
        self.resets = 0

    def reset(self):
        self.resets += 1

    @contextlib.contextmanager
    def timed(self, subject, summarise):
        yield
