"""Hermeneus alerts, a Hermes user plugin."""
import os
import sys
from pathlib import Path

# Not resolved: a linked folder under <home>/plugins/ still belongs to that home.
_HERE = Path(os.path.abspath(__file__)).parent
if str(_HERE) not in sys.path:
    sys.path.append(str(_HERE))        # last, so nothing of ours can shadow a host module


def register(ctx):
    from hermeneus_alerts_addon import entry

    entry.register(ctx, _HERE)
