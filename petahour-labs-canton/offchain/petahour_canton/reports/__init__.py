"""Reports: pandas tables, matplotlib charts and the EVM comparison (BUILD_SPEC d.1).

``tables`` and ``evm`` need only pandas; ``charts`` imports matplotlib, so it is not imported here.
"""

from . import evm, tables

__all__ = ["evm", "tables"]
