"""
InRule Cyber Premium Calculator - Core Client Module

Handles API communication with InRule's rule engine service,
entity state construction, and retention group lookups.
"""

import copy
import json
import logging
import os
from pathlib import Path

import requests
import yaml
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

CONFIG_PATH = Path(__file__).parent / "config.yaml"
TEMPLATE_PATH = Path(__file__).parent / "entity_template.json"


def load_config(config_path: str | Path | None = None) -> dict:
    """Load configuration from YAML file, with environment variable overrides."""
    path = Path(config_path) if config_path else CONFIG_PATH
    with open(path) as f:
        config = yaml.safe_load(f)

    # Environment variable overrides for secrets
    if os.getenv("INRULE_API_KEY"):
        config["api"]["api_key"] = os.getenv("INRULE_API_KEY")
    if os.getenv("INRULE_USERNAME"):
        config["api"]["username"] = os.getenv("INRULE_USERNAME")
    if os.getenv("INRULE_PASSWORD"):
        config["api"]["password"] = os.getenv("INRULE_PASSWORD")
    if os.getenv("INRULE_API_URL"):
        config["api"]["url"] = os.getenv("INRULE_API_URL")
    if os.getenv("INRULE_CATALOG_URL"):
        config["api"]["catalog_url"] = os.getenv("INRULE_CATALOG_URL")

    return config


def load_entity_template(template_path: str | Path | None = None) -> dict:
    """Load the entity state JSON template."""
    path = Path(template_path) if template_path else TEMPLATE_PATH
    with open(path) as f:
        return json.load(f)


class InRuleClient:
    """Client for the InRule Rule Engine Service."""

    def __init__(self, config: dict, template: dict | None = None):
        self.config = config
        self.api_config = config["api"]
        self.retention_map = config.get("retention_map", [])
        self.template = template or load_entity_template()
        self.session = requests.Session()
        self.session.headers.update({
            "Content-Type": "application/json",
            "Accept": "application/json",
            "cache-control": "no-cache",
        })
        if self.api_config.get("api_key"):
            self.session.headers["Authorization"] = f"APIKEY {self.api_config['api_key']}"

    def get_retention_group(self, revenue: int) -> int:
        """Look up the retention group value based on revenue.

        Uses the retention_map from configuration. Each entry has a max_revenue
        threshold (exclusive upper bound) and a retention value. A null max_revenue
        is the catch-all for values above all other thresholds.
        """
        for entry in self.retention_map:
            max_rev = entry.get("max_revenue")
            if max_rev is None:
                return entry["retention"]
            if revenue < max_rev:
                return entry["retention"]
        # Fallback if no catch-all entry exists
        return 250000

    def build_entity_state(
        self,
        business_class: str,
        revenue: int,
        limit_group: str,
        agg_limit_group: str,
        retention_group: int,
    ) -> dict:
        """Build an entity state dict from the template with the given parameters."""
        state = copy.deepcopy(self.template)

        # Set business class (top-level and in businessClasses array)
        state["businessClass"]["name"] = business_class
        state["businessClasses"][0]["businessClass"]["name"] = business_class

        # Set revenue (first rating criteria)
        state["businessClasses"][0]["submissionBusinessClassRatingCriteria"][0]["value"] = revenue

        # Set coverage group parameters
        coverage_group = state["quote"]["options"][0]["optionCoverageGroups"][0]
        coverage_group["groupLimit"] = limit_group
        coverage_group["aggregateLimit"] = agg_limit_group
        coverage_group["retentionGroup"] = retention_group

        return state

    def build_request_body(self, entity_state: dict) -> dict:
        """Build the full InRule API request body wrapping the entity state."""
        return {
            "RuleApp": {
                "Password": self.api_config.get("password", ""),
                "RepositoryRuleAppRevisionSpec": {
                    "RuleApplicationName": self.api_config.get("rule_app_name", "SnapUnderwriting"),
                },
                "RepositoryServiceUri": self.api_config.get("catalog_url", ""),
                "UserName": self.api_config.get("username", ""),
            },
            "EntityState": json.dumps(entity_state),
            "EntityName": self.api_config.get("entity_name", "Submission"),
            "RuleSetName": self.api_config.get("rule_set_name", "RS_Rater"),
        }

    def calculate_premium(
        self,
        business_class: str,
        revenue: int,
        limit_group: str,
        agg_limit_group: str,
        retention_group: int,
    ) -> int:
        """Calculate the premium for a given set of parameters.

        Returns the premium as an integer, matching the VB.NET CInt() behavior.
        """
        entity_state = self.build_entity_state(
            business_class, revenue, limit_group, agg_limit_group, retention_group
        )
        request_body = self.build_request_body(entity_state)

        timeout = self.api_config.get("timeout", 30)
        response = self.session.post(
            self.api_config["url"],
            json=request_body,
            timeout=timeout,
        )
        response.raise_for_status()

        result = response.json()
        entity_state_str = result.get("EntityState", "{}")
        parsed_state = json.loads(entity_state_str)
        premium = parsed_state["quote"]["options"][0]["premium"]
        return int(premium)

    def close(self):
        """Close the underlying HTTP session."""
        self.session.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
