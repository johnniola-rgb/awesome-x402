"""Passive drone and pilot locator.

Receive-only: decodes Remote ID and DJI DroneID broadcasts and triangulates
uncooperative controllers from direction-finding bearings. Never transmits,
jams, connects to, or otherwise interferes with an aircraft or its controller.
"""

__version__ = "1.0.0"
