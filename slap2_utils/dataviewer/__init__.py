from .pynaviz_viewer import build_roi_activity_tensor, build_scope_payload, view_traces

__all__ = ["build_roi_activity_tensor", "build_scope_payload", "view_traces", "main"]


def __getattr__(name):
    if name == "main":
        from .cli import main

        return main
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
