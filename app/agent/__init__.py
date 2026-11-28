__all__ = ["run_turn"]


def __getattr__(name: str):
    if name != "run_turn":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from app.agent.orchestrator import run_turn

    return run_turn
