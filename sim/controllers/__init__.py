from .actuated import ActuatedController
from .adaptive import AdaptiveController
from .fixed import FixedTimeController

CONTROLLERS = {
    "fixed": FixedTimeController,
    "actuated": ActuatedController,
    "adaptive": AdaptiveController,
}
