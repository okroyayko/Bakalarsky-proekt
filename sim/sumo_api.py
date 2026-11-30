"""Jedno miesto, odkial sa importuje traci/sumolib.

USE_LIBSUMO=1 -> rychlejsia verzia bez socketu (vhodne na davkove experimenty),
inak klasicke TraCI (funguje aj so sumo-gui).
"""
import os
import sys

if "SUMO_HOME" not in os.environ:
    try:
        import sumo  # pip balik eclipse-sumo
        os.environ["SUMO_HOME"] = sumo.SUMO_HOME
    except ImportError:
        pass

if "SUMO_HOME" in os.environ:
    tools = os.path.join(os.environ["SUMO_HOME"], "tools")
    if os.path.isdir(tools) and tools not in sys.path:
        sys.path.append(tools)

USE_LIBSUMO = os.environ.get("USE_LIBSUMO", "0") == "1"
if USE_LIBSUMO:
    import libsumo as traci  # noqa: F401
else:
    import traci  # noqa: F401

import traci.constants as tc  # noqa: E402,F401
import sumolib  # noqa: E402,F401
