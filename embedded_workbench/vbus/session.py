"""Session orchestrator binding v1 bus adapters to a single services.json snapshot."""

from __future__ import annotations

from pathlib import Path

from ..services import Services


class VBusSession:
    """Starts all named bus adapters, publishes one services.json, and tears them down."""

    def __init__(self, adapters: dict[str, object], services_path: Path):
        self.adapters = dict(adapters)
        self.services_path = Path(services_path)
        self.services: Services | None = None

    def start(self) -> Services:
        started: list[object] = []
        endpoints: dict[str, str] = {}
        try:
            for name, adapter in self.adapters.items():
                adapter.start()
                started.append(adapter)
                endpoints[name] = adapter.endpoint
            services = Services(endpoints)
            self.services_path.parent.mkdir(parents=True, exist_ok=True)
            services.publish(self.services_path)
            self.services = services
            return services
        except Exception:
            for adapter in reversed(started):
                adapter.close()
            raise

    def close(self) -> None:
        for adapter in reversed(list(self.adapters.values())):
            adapter.close()

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False
