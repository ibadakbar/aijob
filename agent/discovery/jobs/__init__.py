"""Job discovery package — import submodules directly to avoid circular imports."""

__all__ = ["run_job_discovery", "job_dict_to_record"]


def __getattr__(name: str):
    if name in __all__:
        from agent.discovery.jobs import ingest

        return getattr(ingest, name)
    raise AttributeError(name)
