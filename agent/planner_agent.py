# Moved to planner/planner_agent.py as part of the Phase B restructure
# (splitting planning logic out of agent/ to match the documented module
# boundary). Kept as a re-export shim since this workspace can't delete/
# rename files — update any remaining imports to `planner.planner_agent`.
from planner.planner_agent import PlannerAgent  # noqa: F401
