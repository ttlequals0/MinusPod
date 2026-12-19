"""Stand-in for the gunicorn listening socket."""


class FakeSocket:
    def __init__(self, name):
        self.name = name

    def getsockname(self):
        return self.name
