"""Portfolio of Jira projects, GitHub repos, sites, and GA4 properties."""
from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import yaml

# Ticket keys: SIMPLE-12 or HYPHEN-PROD-12 (no hard-coded project prefixes).
ISSUE_KEY_PATTERN = r"(?:[A-Z][A-Z0-9]+(?:-[A-Z][A-Z0-9]+)*)-\d+(?!\.\d)"
ISSUE_KEY_RE = re.compile(rf"^{ISSUE_KEY_PATTERN}$")
ISSUE_KEY_SEARCH_RE = re.compile(rf"\b({ISSUE_KEY_PATTERN})\b", re.IGNORECASE)


def reload_portfolio_config() -> None:
    """Clear cached portfolio document (tests)."""
    _load_portfolio_document.cache_clear()


@lru_cache(maxsize=4)
def _load_portfolio_document(config_inline: str, config_file: str) -> Dict[str, Any]:
    inline = (config_inline or "").strip()
    if inline:
        try:
            data = yaml.safe_load(inline)
        except yaml.YAMLError:
            return {}
        return data if isinstance(data, dict) else {}
    path_str = (config_file or "bigas.portfolio.yaml").strip()
    path = Path(path_str)
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _portfolio_document() -> Dict[str, Any]:
    return _load_portfolio_document(
        os.environ.get("BIGAS_PORTFOLIO_CONFIG") or "",
        os.environ.get("BIGAS_PORTFOLIO_FILE") or "bigas.portfolio.yaml",
    )


def _usage_section() -> Dict[str, Any]:
    raw = _portfolio_document().get("usage")
    return raw if isinstance(raw, dict) else {}


def _billing_section() -> Dict[str, Any]:
    raw = _portfolio_document().get("billing")
    return raw if isinstance(raw, dict) else {}


def _projects_raw() -> List[Dict[str, Any]]:
    rows = _portfolio_document().get("projects") or []
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def _projects_by_key() -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for row in _projects_raw():
        key = str(row.get("key") or "").strip().upper()
        if key:
            out[key] = row
    return out


def legacy_board_display_names() -> Dict[str, str]:
    out: Dict[str, str] = {}
    for key, row in _projects_by_key().items():
        legacy = str(row.get("legacy_board_name") or "").strip()
        if legacy:
            out[key] = legacy
    return out


def hyphenated_project_keys() -> List[str]:
    keys: List[str] = []
    for key in _projects_by_key():
        if "-" in key:
            keys.append(key)
    for key in jira_project_keys():
        if "-" in key and key not in keys:
            keys.append(key)
    return sorted(keys, key=len, reverse=True)


def normalize_project_key(value: Optional[object]) -> str:
    """Coerce ``project_key`` / ``project_keys`` (string or list) to one uppercase Jira key."""
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ""
    return str(value or "").strip().upper()


def parse_csv_map(raw: str) -> Dict[str, str]:
    """Parse ``KEY:value,KEY2:value2`` into a dict (keys uppercased when they look like Jira keys)."""
    from bigas.core.config_utils import parse_mapping_env

    return parse_mapping_env(raw, strict=False)


def jira_project_keys() -> List[str]:
    from bigas.core.settings import get_core_config

    cfg = get_core_config()
    raw = (
        cfg.jira_project_keys
        or cfg.jira_project_key
        or cfg.jira_automation_allowed_projects
        or ""
    )
    keys: List[str] = []
    for part in raw.split(","):
        key = part.strip().upper()
        if key and key not in keys:
            keys.append(key)
    return keys


def repo_map() -> Dict[str, str]:
    """Jira key → owner/repo."""
    from bigas.core.settings import get_core_config

    out: Dict[str, str] = {}
    for key, row in _projects_by_key().items():
        repo = str(row.get("repo") or "").strip()
        if repo:
            out[key] = repo
    parsed = get_core_config().jira_project_repo_map
    out.update({k.strip().upper(): v.strip() for k, v in parsed.items()})
    return out


DEFAULT_AUTOFIX_AUTO_BASES: Tuple[str, ...] = ("develop", "staging-*")


def autofix_auto_bases_for_repo(repo: str) -> List[str]:
    """Whitelist of base branches that allow gateway auto-run for ``autofix_pr``.

    An explicit list on the matching portfolio row is returned as configured,
    including an empty list (scoped auto-run disabled for that repo).
    """
    wanted = (repo or "").strip().lower()
    if wanted:
        for row in _projects_raw():
            mapped = str(row.get("repo") or "").strip()
            if mapped.lower() == wanted:
                bases = row.get("autofix_auto_bases")
                if isinstance(bases, list):
                    return [str(b).strip() for b in bases if str(b).strip()]
                break
    return list(DEFAULT_AUTOFIX_AUTO_BASES)


def repo_base_branch_map() -> Dict[str, str]:
    """owner/repo → default branch."""
    out: Dict[str, str] = {}
    for row in _projects_raw():
        repo = str(row.get("repo") or "").strip()
        branch = str(row.get("branch") or "main").strip() or "main"
        if repo and "/" in repo:
            out[repo] = branch
    raw = (os.environ.get("BIGAS_JIRA_REPO_BASE_BRANCH_MAP") or "").strip()
    if raw:
        for part in raw.split(","):
            part = part.strip()
            if not part or ":" not in part:
                continue
            repo, branch = part.rsplit(":", 1)
            r = repo.strip()
            b = branch.strip()
            if r and b and "/" in r:
                out[r] = b
    return out


def local_path_map() -> Dict[str, str]:
    """Optional Jira key → local checkout path (for operator docs / future local tooling)."""
    from bigas.core.settings import get_core_config

    parsed = get_core_config().project_local_path_map
    return {k.upper(): v for k, v in parsed.items()}


def local_path_for_project(project_key: Optional[str]) -> Optional[str]:
    key = (project_key or "").strip().upper()
    if not key:
        return None
    path = (local_path_map().get(key) or "").strip()
    if path:
        return path or None
    row = _projects_by_key().get(key)
    if row:
        p = str(row.get("path") or "").strip()
        return p or None
    return None


def board_name_for_project(project_key: str) -> str:
    key = (project_key or "").strip().upper()
    if not key:
        return ""
    return f"{key} Board"


def board_name_migration_target(
    project_key: str, current_name: Optional[str]
) -> Optional[str]:
    """Return canonical board name when ``current_name`` is a retired default."""
    key = (project_key or "").strip().upper()
    legacy = legacy_board_display_names().get(key)
    if not legacy or (current_name or "").strip() != legacy:
        return None
    return board_name_for_project(key)


def _aliases_for_project(key: str, row: Dict[str, Any]) -> List[str]:
    aliases = [key.lower(), key]
    for item in row.get("aliases") or []:
        text = str(item).strip()
        if text:
            aliases.append(text.lower())
    name = str(row.get("name") or "").strip()
    if name and name.upper() != key:
        aliases.append(name.lower())
    repo = str(row.get("repo") or "").strip()
    if repo:
        aliases.append(repo.lower())
        aliases.append(repo.split("/")[-1].lower())
    return aliases


def project_aliases_map() -> Dict[str, List[str]]:
    """Project key → alias strings (from portfolio file)."""
    out: Dict[str, List[str]] = {}
    for key, row in _projects_by_key().items():
        out[key] = _aliases_for_project(key, row)
    return out


def site_to_project_map() -> Dict[str, str]:
    from bigas.core.settings import get_core_config

    mapping: Dict[str, str] = {}
    for key, row in _projects_by_key().items():
        for site in row.get("sites") or []:
            host = str(site).strip().lower()
            host = re.sub(r"^https?://", "", host).split("/")[0]
            if host:
                mapping[host] = key
                if not host.startswith("www."):
                    mapping[f"www.{host}"] = key
    for url in get_core_config().monitor_urls.split(","):
        host = url.strip().lower()
        host = re.sub(r"^https?://", "", host).split("/")[0]
        if not host or host in mapping:
            continue
        for project_key, aliases in project_aliases_map().items():
            if any(
                alias.replace(" ", "") in host.replace(".", "") or alias in host
                for alias in aliases
                if len(alias) >= 3
            ):
                mapping[host] = project_key
                break
    return mapping


def ga4_property_map() -> Dict[str, str]:
    """Jira key or hostname → GA4 property ID.

    Portfolio ``ga4_property`` is the base. ``BIGAS_GA4_PROPERTY_MAP`` overrides
    those entries. ``GA4_PROPERTY_ID`` is always ``DEFAULT`` when set, so
    unmapped projects still have a fallback.
    """
    from bigas.core.settings import get_core_config

    out: Dict[str, str] = {}
    for key, row in _projects_by_key().items():
        prop = str(row.get("ga4_property") or "").replace("properties/", "").strip()
        if prop:
            out[key] = prop
            out[key.lower()] = prop
    parsed = get_core_config().ga4_property_map
    for key, value in parsed.items():
        prop = value.replace("properties/", "").strip()
        if not prop:
            continue
        out[key.upper()] = prop
        out[key.lower()] = prop
    default = get_core_config().ga4_property_id.replace("properties/", "").strip()
    if default:
        out["DEFAULT"] = default
    return out


def project_name_map() -> Dict[str, str]:
    """Project key → display name. ``BIGAS_PROJECT_NAME_MAP=ACME:Acme Shop`` overlays."""
    from bigas.core.settings import get_core_config

    out: Dict[str, str] = {}
    for key, row in _projects_by_key().items():
        name = str(row.get("name") or "").strip()
        if name:
            out[key] = name
    parsed = get_core_config().project_name_map
    out.update({k.strip().upper(): v.strip() for k, v in parsed.items() if v.strip()})
    return out


def brand_name(project_key: Optional[str]) -> str:
    key = (project_key or "").strip().upper()
    if not key:
        return "Unknown brand"
    return project_name_map().get(key) or key


def site_urls_for_project(project_key: Optional[str]) -> List[str]:
    key = (project_key or "").strip().upper()
    if not key:
        return []
    urls: List[str] = []
    sites = site_to_project_map()
    for host, mapped in sites.items():
        if mapped == key and not host.startswith("www."):
            urls.append(f"https://{host}")
    return urls


def project_aliases(project_key: str) -> List[str]:
    key = (project_key or "").strip().upper()
    aliases = list(project_aliases_map().get(key, []))
    if not aliases:
        aliases = [key.lower(), key]
    custom_name = project_name_map().get(key)
    if custom_name and custom_name.upper() != key:
        aliases.append(custom_name.lower())
    repo = repo_map().get(key) or ""
    if repo:
        aliases.append(repo.lower())
        aliases.append(repo.split("/")[-1].lower())
    for host, mapped in site_to_project_map().items():
        if mapped == key:
            aliases.append(host)
            aliases.append(host.split(":")[0])
    return sorted({a.strip().lower() for a in aliases if a.strip()}, key=len, reverse=True)


def known_project_keys() -> List[str]:
    keys = list(jira_project_keys())
    for key in _projects_by_key():
        if key not in keys:
            keys.append(key)
    return keys


def portfolio_key_phrase() -> str:
    """Comma-separated portfolio keys for prompts. Generic when none are configured."""
    keys = known_project_keys()
    if not keys:
        return "configured portfolio keys"
    if len(keys) > 16:
        return ", ".join(keys[:16]) + ", …"
    return ", ".join(keys)


def versioned_release_project_keys() -> List[str]:
    """Projects whose feature PRs target a versioned release branch (``release: staging``)."""
    keys: List[str] = []
    for key, row in _projects_by_key().items():
        release = str(row.get("release") or "").strip()
        if not release or release.lower() in {"main", "master", "development"}:
            continue
        keys.append(key)
    try:
        from bigas.resources.product.release_workflow import (
            project_branch_mapping_from_env,
            uses_versioned_feature_branches,
        )

        for key, mapped in project_branch_mapping_from_env().items():
            if not key or key == "DEFAULT" or key in keys:
                continue
            if uses_versioned_feature_branches(mapped):
                keys.append(key)
    except Exception:
        pass
    return keys


def versioned_release_subject() -> str:
    """Noun phrase for the project or projects that use versioned staging PRs."""
    keys = versioned_release_project_keys()
    if len(keys) == 1:
        return f"a {keys[0]}"
    if keys:
        return "a versioned-release project (" + ", ".join(keys) + ")"
    return "a versioned-release project"


def project_key_from_issue_key(issue_key: Optional[str]) -> str:
    """Project key for ``ACME-12`` or ``STORE-PROD-12``."""
    raw = (issue_key or "").strip().upper()
    if not raw:
        return ""
    for key in hyphenated_project_keys():
        if raw == key or re.fullmatch(rf"{re.escape(key)}-\d+", raw):
            return key
    if "-" not in raw:
        return raw
    return raw.split("-", 1)[0]


def issue_number_from_key(issue_key: Optional[str], prefix: str) -> Optional[int]:
    display = (issue_key or "").strip().upper()
    prefix_u = (prefix or "").strip().upper()
    needle = f"{prefix_u}-"
    if not prefix_u or not display.startswith(needle):
        return None
    rest = display[len(needle) :]
    if rest.isdigit():
        return int(rest)
    return None


def resolve_project(text: str) -> Optional[str]:
    """Return a Jira project key mentioned in free text, or None."""
    blob = (text or "").lower()
    if not blob:
        return None
    keys = known_project_keys()
    for key in keys:
        if re.search(rf"\b{re.escape(key.lower())}(?:-\d+)?\b", blob):
            return key
    alias_pairs: List[Tuple[str, str]] = []
    for key in keys:
        for alias in project_aliases(key):
            if len(alias) < 3:
                continue
            alias_pairs.append((alias, key))
    alias_pairs.sort(key=lambda pair: len(pair[0]), reverse=True)
    for alias, key in alias_pairs:
        if alias in blob:
            return key
    return None


def ga4_hostname_constraint(project_key: Optional[str]) -> Optional[str]:
    key = (project_key or "").strip().upper()
    if not key:
        return None
    prop = ga4_property_for_project(key)
    if not prop:
        return None
    sharers = [
        name
        for name, value in ga4_property_map().items()
        if name.isupper() and name != "DEFAULT" and value == prop
    ]
    if len(sharers) < 2:
        return None
    urls = site_urls_for_project(key)
    if not urls:
        return None
    raw = (urls[0] or "").strip()
    if not raw:
        return None
    parsed = urlsplit(raw if "://" in raw else f"https://{raw}")
    return parsed.hostname or None


def ga4_property_for_project(project_key: Optional[str]) -> Optional[str]:
    from bigas.core.settings import get_core_config

    if not project_key:
        default = get_core_config().ga4_property_id.replace("properties/", "").strip()
        return default or None
    mapping = ga4_property_map()
    key = project_key.strip().upper()
    explicit = mapping.get(key) or mapping.get(project_key.strip().lower())
    if explicit:
        return explicit
    return mapping.get("DEFAULT") or None


def resolve_ga4_property(
    question: str,
    *,
    project_key: Optional[object] = None,
    property_id: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Return (property_id, project_key, error_message)."""
    explicit = (property_id or "").replace("properties/", "").strip()
    if explicit:
        key = normalize_project_key(project_key) or resolve_project(question)
        return explicit, key or None, None

    key = normalize_project_key(project_key) or resolve_project(question)
    if key:
        prop = ga4_property_for_project(key)
        if not prop:
            configured = sorted(
                k for k in ga4_property_map() if k.isupper() and k != "DEFAULT"
            )
            return (
                None,
                key,
                (
                    f"No GA4 property is configured for {key}. "
                    f"Add it to BIGAS_GA4_PROPERTY_MAP (currently: {', '.join(configured) or 'none'}). "
                    "Do not query another project's Analytics property."
                ),
            )
        return prop, key, None

    default = ga4_property_for_project(None)
    return default, None, None


def scrub_analytics_question(question: str, project_key: Optional[str] = None) -> str:
    text = question or ""
    key = (project_key or resolve_project(text) or "").upper()
    if not key:
        return text.strip()
    scrubbed = text
    for alias in project_aliases(key):
        if len(alias) < 3:
            continue
        scrubbed = re.sub(rf"\b{re.escape(alias)}\b", " ", scrubbed, flags=re.IGNORECASE)
    scrubbed = re.sub(r"\s+", " ", scrubbed).strip(" ,.-")
    return scrubbed or "How is traffic going recently? Include suggestions."


def prompt_block() -> str:
    keys = known_project_keys() or list(repo_map().keys())
    repos = repo_map()
    ga4 = ga4_property_map()
    sites = site_to_project_map()
    lines = [
        "You work across ALL of these projects — not a single company.",
        "",
        "| Jira | GitHub repo | Site | GA4 |",
        "|---|---|---|---|",
    ]
    for key in keys:
        repo = repos.get(key, "—")
        site = next(
            (host for host, mapped in sites.items() if mapped == key and not host.startswith("www.")),
            "—",
        )
        prop = ga4.get(key) or "not configured"
        lines.append(f"| {key} | {repo} | {site} | {prop} |")
    lines.extend(
        [
            "",
            "When the user names a product, site, repo, or Jira key, use that project.",
            "For analytics, pass project_key to ask_analytics_question. Shared properties are filtered to that site's hostname. Never treat the brand name as a GA4 hostname filter.",
            "If GA4 is not configured for that project, say so — do not query another property.",
            "For new development work, ask the user to create/drag a Jira issue in that project "
            "(Research → Design → In Progress AI) so Bigas can open a PR on the mapped repo.",
            "For an existing pull request, use review_and_comment_pr with pr_url or repo + pr_number "
            "(a GitHub PR URL is enough).",
        ]
    )
    return "\n".join(lines)


def billing_gcp_export_projects() -> List[str]:
    section = _billing_section()
    raw = section.get("gcp_billing_export_projects")
    if isinstance(raw, list):
        return [str(p).strip() for p in raw if str(p).strip()]
    return []


def usage_gcp_project_to_board() -> Dict[str, str]:
    section = _usage_section()
    raw = section.get("gcp_project_map")
    out: Dict[str, str] = {}
    if isinstance(raw, dict):
        for gcp_id, board in raw.items():
            pid = str(gcp_id or "").strip()
            key = str(board or "").strip().upper()
            if pid and key:
                out[pid] = key
    return out


def usage_infra_repo_to_board() -> Dict[str, str]:
    section = _usage_section()
    raw = section.get("infra_repo_map")
    out: Dict[str, str] = {}
    if isinstance(raw, dict):
        for repo, board in raw.items():
            r = str(repo or "").strip().lower()
            key = str(board or "").strip().upper()
            if r and key:
                out[r] = key
    return out


def usage_llm_gcp_projects() -> List[str]:
    section = _usage_section()
    raw = section.get("llm_usage_gcp_projects")
    if isinstance(raw, list):
        return [str(p).strip() for p in raw if str(p).strip()]
    return []


def usage_shared_vm_board_key() -> str:
    section = _usage_section()
    return str(section.get("shared_vm_board_key") or "SHARED_VM").strip().upper() or "SHARED_VM"


def usage_app_to_project() -> Dict[str, str]:
    out: Dict[str, str] = {}
    for key, row in _projects_by_key().items():
        for app in row.get("usage_apps") or []:
            app_id = str(app).strip().lower()
            if app_id:
                out[app_id] = key
    return out


def usage_feature_prefixes() -> List[Tuple[str, str]]:
    pairs: List[Tuple[str, str]] = []
    for key, row in _projects_by_key().items():
        for prefix in row.get("feature_prefixes") or []:
            p = str(prefix).strip().lower()
            if p:
                pairs.append((p, key))
    return pairs


def deploy_workflow_map() -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for key, row in _projects_by_key().items():
        deploy = row.get("deploy")
        if isinstance(deploy, list):
            names = [str(w).strip() for w in deploy if str(w).strip()]
            if names:
                out[key] = names
    return out


def deploy_repo_map() -> Dict[str, str]:
    out: Dict[str, str] = {}
    for key, row in _projects_by_key().items():
        deploy_repo = str(row.get("deploy_repo") or "").strip()
        if deploy_repo:
            out[key] = deploy_repo
    return out


def _resolve_portfolio_env_reference(value: str) -> str:
    text = (value or "").strip()
    if text.startswith("${") and text.endswith("}"):
        return (os.environ.get(text[2:-1].strip()) or "").strip()
    return text


def cloudflare_zone_id_env_name(project_key: str) -> str:
    """Shell-safe ``CLOUDFLARE_ZONE_ID_<KEY>``. Hyphens become underscores."""
    key = (project_key or "").strip().upper()
    safe = re.sub(r"[^A-Za-z0-9_]", "_", key)
    if not safe or safe[0].isdigit():
        safe = f"P_{safe}" if safe else "P"
    return f"CLOUDFLARE_ZONE_ID_{safe}"


def _zone_id_from_env_map(project_key: str) -> str:
    """``BIGAS_CLOUDFLARE_ZONE_MAP`` value for ``project_key`` (uppercase keys)."""
    parsed = parse_csv_map(os.environ.get("BIGAS_CLOUDFLARE_ZONE_MAP") or "")
    for raw_key, raw_value in parsed.items():
        if str(raw_key).strip().upper() == project_key:
            return str(raw_value).strip()
    return ""


def cloudflare_config_for_project(project_key: Optional[str]) -> Optional[Dict[str, str]]:
    """Zone id + primary domain for a portfolio project.

    ``BIGAS_CLOUDFLARE_ZONE_MAP`` overrides ``cloudflare.zone_id``.
    ``CLOUDFLARE_ZONE_ID_<PROJECT>`` (or ``cloudflare.zone_id_env``) supplies a
    zone when YAML has none. Both env sources work without a ``cloudflare:``
    block. ``cloudflare.enabled: false`` disables the project.
    """
    key = (project_key or "").strip().upper()
    if not key:
        return None
    row = _projects_by_key().get(key)
    if not row:
        return None
    cf = row.get("cloudflare")
    cf_dict = cf if isinstance(cf, dict) else {}
    if cf_dict.get("enabled") is False:
        return None
    zone_id = _zone_id_from_env_map(key)
    if not zone_id and cf_dict:
        zone_id = _resolve_portfolio_env_reference(str(cf_dict.get("zone_id") or "").strip())
    if not zone_id:
        if cf_dict:
            zone_env = str(cf_dict.get("zone_id_env") or "").strip() or cloudflare_zone_id_env_name(key)
        else:
            zone_env = cloudflare_zone_id_env_name(key)
        if zone_env:
            zone_id = (os.environ.get(zone_env) or "").strip()
    if not zone_id:
        return None
    domain = ""
    for site in row.get("sites") or []:
        host = str(site).strip().lower()
        host = re.sub(r"^https?://", "", host).split("/")[0]
        if host:
            domain = host
            break
    return {"zone_id": zone_id, "domain": domain}


def integration_config(name: str) -> Dict[str, Any]:
    raw = _portfolio_document().get("integrations")
    if not isinstance(raw, dict):
        return {}
    block = raw.get(name)
    return block if isinstance(block, dict) else {}


def pr_review_invite_rules_repo() -> str:
    """owner/repo (lower) that gets workspace-invite PR review false-positive rules."""
    for key, row in _projects_by_key().items():
        if row.get("pr_review_invite_rules"):
            return (repo_map().get(key) or "").strip().lower()
    return ""


def staging_environment_specs() -> Dict[str, Dict[str, Any]]:
    raw = _portfolio_document().get("staging_environments")
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for key, value in raw.items():
        norm = str(key or "").strip().upper()
        if norm and isinstance(value, dict):
            out[norm] = value
    return out
