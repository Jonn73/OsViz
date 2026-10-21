import contextlib


class FakeClient:
    """Stands in for osviz.client.OpenStackClient: hands backends a fake SDK connection."""

    def __init__(self, conn=None, cloud="test-cloud", region=None):
        self.conn = conn
        self.resets = 0
        self.cloud, self.region = cloud, region

    def describe(self):
        return self.cloud, self.region

    def reset(self):
        self.resets += 1

    @contextlib.contextmanager
    def timed(self, subject, summarise):
        yield
