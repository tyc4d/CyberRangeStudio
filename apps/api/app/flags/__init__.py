"""Automatic flag planting.

``profiles``  the fixed whitelist of places a flag may go, the planner rule that picks one, and the
              digest that binds the choice into the topology approval.
``keys``      the key file (with key ids) that per-round flags are derived from.
``rounds``    runtime state: one flag round per lab. Never part of the Scenario IR.
``planter``   ``plant_and_verify``: the one fenced write + exact read-back, used by every deploy path.

No flag value and no key ever leaves this package except as the argument of the guest command
that writes it and as the return value of the role-gated instructor reveal.
"""
