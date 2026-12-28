class FactoryError(Exception):
    """A stopped step the user has to know about. The run can be retried."""


class Busy(FactoryError):
    """Another process works on a run, and serves it at the URL."""

    def __init__(self, url: str) -> None:
        self.url = url
        where = f"Follow it and answer it at {url}" if url else "Wait for it."
        super().__init__(f"Another run is working. {where}")
