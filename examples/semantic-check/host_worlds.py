"""Compatibility entry point for the original host.feasible_activities.v1 example.

New hosts can import record_worlds and check_record from memdsl.applicability.
Their records also work with memdsl check --intent-decision.
"""
from functools import partial

from memdsl.applicability import check_record, record_worlds as _record_worlds


record_worlds = partial(_record_worlds, schema_version="host.feasible_activities.v1")
