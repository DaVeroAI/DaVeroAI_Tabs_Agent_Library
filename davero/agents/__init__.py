"""Agent registry: catalog number -> agent class."""
from .a01_reporting_pack import ReportingPackAgent
from .a02_commitments import CommitmentsAgent
from .a03_usage_feed import UsageFeedAgent
from .a04_contract_sync import ContractSyncAgent
from .a05_portals_cash import PortalsCashAgent

AGENTS = {cls.card.id: cls for cls in [ReportingPackAgent, CommitmentsAgent, UsageFeedAgent, ContractSyncAgent, PortalsCashAgent]}
