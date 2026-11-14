"""Operating-system core primitives (Love Babbar OS One-Shot alignment).

This package contains small, self-contained, standard-curriculum
implementations of classical OS synchronisation and scheduling problems.
They are used by the NEXUS workers, incident registry and remediation
executor, but have no dependency on PostgreSQL, Redis or the network, so
they can be exercised in isolation.
"""

from .producer_consumer import *
from .readers_writers import *
from .bankers_algorithm import *
from .lru_cache import *
from .scheduler import *
from .thread_pool import *
