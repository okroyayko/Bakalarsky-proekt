from .actuated import ActuatedController
from .adaptive import AdaptiveController
from .fixed import FixedTimeController
from .manual import ManualPlanController

CONTROLLERS = {
    "fixed": FixedTimeController,
    "actuated": ActuatedController,
    "adaptive": AdaptiveController,
    "manual": ManualPlanController,
}
