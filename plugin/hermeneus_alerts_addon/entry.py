"""register(ctx): the platform, six callbacks, and serving for other profiles."""
from . import adapter, sender, serving
from .profile import ProfileAlerts


def register(ctx, plugin_dir):
    own = ProfileAlerts(str(ctx.profile_name or ""), plugin_dir)
    for name, hook in own.hooks.items():
        ctx.register_hook(name, hook)
    adapter.register(ctx)
    served = serving.start(lambda profile: ProfileAlerts(profile, plugin_dir))

    def unload():
        others = served.stop() if served else []
        sender.close_all([own.sender, *others])

    if hasattr(ctx, "on_unload"):
        ctx.on_unload(unload)
