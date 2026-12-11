# Copyright (c) Meta Platforms, Inc. and affiliates.
# All rights reserved.
#
# This source code is licensed under the BSD-style license found in the
# LICENSE file in the root directory of this source tree.

# pyre-unsafe

import json

import logging
import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set


logger = logging.getLogger(__name__)

# Report kinds that can be held for review, see EmailConfig.review_kinds.
REVIEW_KINDS = ("test-failure", "merge-conflict")


class UnsupportedConfigVersion(ValueError):
    def __init__(self, version: int) -> None:
        super().__init__(f"Unsupported config version {version}")


class InvalidConfig(ValueError):
    pass


@dataclass
class GithubAppAuthConfig:
    app_id: int
    installation_id: int
    private_key: str

    @classmethod
    def _read_private_key(cls, private_key_path: os.PathLike) -> str:
        try:
            with open(private_key_path) as f:
                return f.read()
        except OSError as e:
            raise InvalidConfig(
                f"Failed to read Github AppAuth private key {private_key_path}"
            ) from e

    @classmethod
    def from_json(cls, json: Dict) -> "GithubAppAuthConfig":
        private_key_config = json.keys() & {
            "private_key",
            "private_key_path",
        }
        if len(private_key_config) != 1:
            raise InvalidConfig(
                "Github AppAuth config expect to have private_key OR private_key_path"
            )

        private_key = json.get("private_key")
        if private_key_path := json.get("private_key_path"):
            private_key = cls._read_private_key(private_key_path)

        if not private_key:
            raise InvalidConfig("Failed to load Github AppAuth private key")

        try:
            return cls(
                app_id=json["app_id"],
                installation_id=json["installation_id"],
                private_key=private_key,
            )
        except KeyError as e:
            raise InvalidConfig(e)


@dataclass
class BranchConfig:
    repo: str
    upstream_repo: str
    upstream_branch: str
    ci_repo: str
    ci_branch: str
    github_oauth_token: Optional[str]
    github_app_auth: Optional[GithubAppAuthConfig]

    @classmethod
    def from_json(cls, json: Dict) -> "BranchConfig":
        github_app_auth_config: Optional[GithubAppAuthConfig] = None
        if app_auth_json := json.get("github_app_auth"):
            try:
                github_app_auth_config = GithubAppAuthConfig.from_json(app_auth_json)
            except InvalidConfig as e:
                logger.warning(f"Failed to parse Github AppAuth config: {e}")

        return cls(
            repo=json["repo"],
            upstream_repo=json["upstream"],
            upstream_branch=json.get("upstream_branch", "master"),
            ci_repo=json["ci_repo"],
            ci_branch=json["ci_branch"],
            github_oauth_token=json.get("github_oauth_token", None),
            github_app_auth=github_app_auth_config,
        )


@dataclass
class EmailConfig:
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_from: str
    smtp_pass: str
    smtp_to: List[str]
    smtp_cc: List[str]
    smtp_http_proxy: Optional[str]
    # List of email addresses of patch submitters to whom we send email
    # notifications only for *their* very submission. This attribute is meant to
    # be temporary while the email notification feature is being rolled out.
    # Once we send email notifications to all patch submitters it can be
    # removed.
    submitter_allowlist: List[re.Pattern]
    # Ignore the `submitter_allowlist` entries and send emails to all patch
    # submitters, unconditionally.
    ignore_allowlist: bool
    # Use smtps, or smtp with SSL/TLS.
    smtp_tls: bool
    # Specify the path of a file which contains the template text to build e-
    # mail body. Refer to EMAIL_TEMPLATE* in 'branch_worker.py'.
    template_base: str
    template_merge_conflict: str
    template_success: str
    template_failure: str
    # If send out e-mail on success
    report_success: bool
    # If send out e-mail when a series does not apply to any branch
    report_merge_conflict: bool = False
    # Hold reports of the kinds in `review_kinds` as drafts on the PR until one
    # of `reviewers` (GitHub logins) approves or rejects them with a label.
    # Drafts nobody reviews within `review_timeout_days` expire unsent.
    review_required: bool = False
    reviewers: List[str] = field(default_factory=list)
    review_kinds: List[str] = field(default_factory=lambda: list(REVIEW_KINDS))
    review_timeout_days: int = 7
    # Addresses told about each new draft, in addition to the PR comment
    review_notify: List[str] = field(default_factory=list)

    @classmethod
    def read_templates(cls, json: Dict) -> Dict:
        keys = ("template_base", "template_merge_conflict",
                "template_success",  "template_failure")
        templates = {}
        for key in keys:
            path = json.get(key, None)
            value = None
            if path:
                with open(path, 'r') as file:
                    value = file.read()
            templates.update([(key, value)])
        return templates

    @classmethod
    def from_json(cls, json: Dict) -> "EmailConfig":
        templates = cls.read_templates(json)
        review_required = json.get("review_required", False)
        reviewers = json.get("reviewers", [])
        review_kinds = json.get("review_kinds", list(REVIEW_KINDS))
        if review_required and not reviewers:
            raise InvalidConfig("email.review_required needs email.reviewers")
        if unknown := set(review_kinds) - set(REVIEW_KINDS):
            raise InvalidConfig(f"Unknown email.review_kinds: {sorted(unknown)}")
        return cls(
            smtp_host=json["host"],
            smtp_port=json.get("port", 465),
            smtp_user=json.get("user", None),
            smtp_from=json["from"],
            smtp_pass=json.get("pass", None),
            smtp_to=json.get("to", []),
            smtp_cc=json.get("cc", []),
            smtp_http_proxy=json.get("http_proxy", None),
            submitter_allowlist=[
                re.compile(pattern) for pattern in json.get("submitter_allowlist", [])
            ],
            ignore_allowlist=json.get("ignore_allowlist", False),
            smtp_tls=json.get("use_tls", True),
            template_base=templates["template_base"],
            template_merge_conflict=templates["template_merge_conflict"],
            template_success=templates["template_success"],
            template_failure=templates["template_failure"],
            report_success=json.get("report_success", False),
            report_merge_conflict=json.get("report_merge_conflict", False),
            review_required=review_required,
            reviewers=reviewers,
            review_kinds=review_kinds,
            review_timeout_days=json.get("review_timeout_days", 7),
            review_notify=json.get("review_notify", []),
        )


@dataclass
class PatchworksConfig:
    base_url: str
    project: str
    search_patterns: List[Dict]
    lookback: int
    user: Optional[str]
    token: Optional[str]

    @classmethod
    def from_json(cls, json: Dict) -> "PatchworksConfig":
        return cls(
            base_url=json["server"],
            project=json["project"],
            search_patterns=json["search_patterns"],
            lookback=json["lookback"],
            user=json.get("api_username", None),
            token=json.get("api_token", None),
        )


@dataclass
class DaemonConfig:
    # How many passes in a row may fail before the daemon gives up
    max_concurrent_restarts: int = 1
    # Seconds to wait after a successful pass
    loop_delay: int = 60
    # Seconds to wait after a failed pass; defaults to loop_delay
    restart_delay: int = 60

    @classmethod
    def from_json(cls, json: Dict) -> "DaemonConfig":
        loop_delay = json.get("loop_delay", 60)
        values = {
            "max_concurrent_restarts": json.get("max_concurrent_restarts", 1),
            "loop_delay": loop_delay,
            "restart_delay": json.get("restart_delay", loop_delay),
        }
        for key, value in values.items():
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise InvalidConfig(f"daemon.{key} must be a non-negative integer")
        return cls(**values)


@dataclass
class KPDConfig:
    version: int
    patchwork: PatchworksConfig
    email: Optional[EmailConfig]
    branches: Dict[str, BranchConfig]
    tag_to_branch_mapping: Dict[str, List[str]]
    base_directory: str
    certificate_path: Optional[str]
    # Name of the GithubLogExtractor to parse CI job logs with, see
    # GITHUB_LOG_EXTRACTORS. Unset means guess from the patchwork project.
    log_extractor: Optional[str] = None
    daemon: DaemonConfig = field(default_factory=DaemonConfig)

    @classmethod
    def from_json(cls, json: Dict) -> "KPDConfig":
        try:
            version = int(json["version"])
        except (KeyError, IndexError) as e:
            raise InvalidConfig("Invalid KPD config") from e

        # Currently we only support config v3
        if version != 3:
            raise UnsupportedConfigVersion(version)

        tag_to_branch_mapping = json["tag_to_branch_mapping"]
        branch_names = json["branches"].keys()

        for branches in tag_to_branch_mapping.values():
            for branch in branches:
                if branch not in branch_names:
                    raise InvalidConfig(
                        f"Branch *{branch}* in `tag_to_branch_mapping` is not defined in `branches`"
                    )

        return cls(
            version=3,
            tag_to_branch_mapping=tag_to_branch_mapping,
            patchwork=PatchworksConfig.from_json(json["patchwork"]),
            email=EmailConfig.from_json(json["email"]) if "email" in json else None,
            branches={
                name: BranchConfig.from_json(json_config)
                for name, json_config in json["branches"].items()
            },
            base_directory=json["base_directory"],
            certificate_path=json.get("certificate_path", None),
            log_extractor=json.get("log_extractor", None),
            daemon=DaemonConfig.from_json(json.get("daemon", {})),
        )

    @classmethod
    def from_file(cls, path: os.PathLike) -> "KPDConfig":
        with open(path) as f:
            json_config = json.load(f)
            return cls.from_json(json_config)
