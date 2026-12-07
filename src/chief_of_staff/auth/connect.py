# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Checking a pasted credential and saving it -- in one place, for both callers.

``store_gateway_key`` is the odd one out among the three store-and-verify
functions here: it does not verify before storing, it registers with Lemonade,
not the credential's own upstream. See its docstring for why that inversion
is correct for this one credential and nowhere else.

``cos auth github`` and ``POST /auth/github`` are the same operation reached two
ways, and they must not be two implementations of it. The first draft of this
had the route reimplement store-then-verify-then-roll-back in its handler, which
needed four paragraphs explaining how the route's copy deliberately differed
from the CLI's -- two implementations of credential-save semantics, documented
as disagreeing, is the defect rather than the mitigation. This follows the grain
``api/routes/models.py`` was written against: the route resolves inputs, calls
one domain function, and maps its outcome to a status code.

**Verify first, then store once.** Both upstream clients take an injectable
``SecretStore`` and read their credential through it, so nothing requires a
value to be in the real store before it can be checked -- and inverting the
order deletes the rollback apparatus entirely rather than mitigating it:

* There is no rollback window. ``SecretStore.set()`` destroys the other
  backend's copy as it writes, so under store-then-verify a short bad paste
  over a long vault-backed Jira header leaves the previous value existing only
  in process memory until the verify returns.
* There is no restore-previous path to get wrong: a bad paste never touches a
  working credential, because it is never written.
* The evidence stops contradicting itself. With a prior token present, a bad
  paste now leaves ``/auth/status`` showing the connector OK -- correct, and
  obviously so. Under restore-on-reject the same observation read as a *failed*
  rollback.

**Graph is not here, deliberately.** It is multi-step and stateful, owns
``DEVICE_CODE_NAME``, and has a "come back later" outcome ``VerifyResult`` has
no shape for. Folding it in would need a fourth ``Verdict`` member that means
something different in kind from the other three. It stays in ``graph_auth.py``.

**Nothing in this module puts credential material into a message.** Not into a
``detail``, not into a ``describe()`` line, not into an event payload. The Jira
path is why that is a rule rather than a habit: the stored value goes into an
outbound header with no validation, h11 rejects a CRLF, and its error message
*is the value* -- which ``UpstreamError`` then carries 400 characters of. A
user pasting two lines out of a wiki is enough to trigger it. Hence both the
printable-ASCII gate below and the rule that an upstream exception's text never
reaches a caller: a fixed sentence plus the exception *type* instead.
"""

from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import httpx

from ..errors import AuthError, JiraToolError
from ..net.tls import ssl_context
from .secrets import SecretStore

if TYPE_CHECKING:
    from ..config import Settings

# Printable ASCII only. Both credentials end up in an HTTP header, where
# anything outside this range is either a request-splitting attempt or a
# paste accident -- and in both cases the *error* is what leaks the value.
# Rejecting here also kills the `UnicodeEncodeError` variant, whose message
# quotes the offending character and its offset.
_PRINTABLE = re.compile(r"\A[\x20-\x7E]+\Z")

GITHUB_API = "https://api.github.com"
_TIMEOUT_S = 30.0


class Verdict(StrEnum):
    """What the upstream said about a pasted credential.

    Three values rather than two independent booleans. ``{"stored": ...,
    "verified": ...}`` admits ``stored=False, verified=True``, which is not a
    state this operation can be in.
    """

    VERIFIED = "verified"  # upstream accepted it; stored
    UNVERIFIED = "unverified"  # the check call could not be made at all; stored anyway
    REJECTED = "rejected"  # upstream refused it definitively; NEVER stored


@dataclass(frozen=True, slots=True)
class VerifyResult:
    """What happened, in terms a CLI line and an HTTP body can both be built from.

    Modelled on ``models/provider.py``'s result object, the repo's existing
    "we did a thing upstream, here is what it means" shape. ``length`` and
    ``sha256_12`` are computed in this module and never by a caller: the CLI
    computed them in two places before this existed, and the route would have
    made four.
    """

    credential: str  # "github" | "jira"
    verdict: Verdict
    length: int
    sha256_12: str
    account: str = ""  # login, or the endpoint URL for Jira
    detail: str = ""
    remedy: str = ""

    @property
    def stored(self) -> bool:
        return self.verdict is not Verdict.REJECTED

    def describe(self) -> str:
        """The CLI's console line.

        Never includes ``detail``: it is the field most likely to have been
        built from an upstream message, and a line printed to a terminal is
        the one sink a user pastes into a bug report. The caller prints
        ``detail`` separately if it wants it -- scrubbed, by construction of
        every branch below.
        """
        if self.verdict is Verdict.REJECTED:
            return f"{self.credential} rejected that value. Nothing was stored."
        stored = f"Stored {self.length} chars, sha256[:12]={self.sha256_12}"
        if self.verdict is Verdict.VERIFIED:
            return f"{stored}; connected as {self.account}" if self.account else stored
        return f"{stored}, but the check call could not be made."


def _fingerprint(value: str) -> tuple[int, str]:
    return len(value), hashlib.sha256(value.encode()).hexdigest()[:12]


def _rejected(credential: str, value: str, detail: str, remedy: str = "") -> VerifyResult:
    length, digest = _fingerprint(value)
    return VerifyResult(
        credential=credential,
        verdict=Verdict.REJECTED,
        length=length,
        sha256_12=digest,
        detail=detail,
        remedy=remedy,
    )


def _malformed(credential: str, value: str) -> VerifyResult | None:
    """Reject anything that cannot safely become a header value.

    Returns the rejection, or ``None`` when the value is fine. The message
    names no part of the value -- the whole point is that the *error* is the
    leak, so describing what was wrong with it in detail would reintroduce it.
    """
    if not value:
        return _rejected(credential, value, "Nothing was pasted.")
    if not _PRINTABLE.match(value):
        return _rejected(
            credential,
            value,
            "That value contains characters that cannot go in an HTTP header "
            "(a line break, or a non-ASCII character).",
            remedy="Paste the credential on a single line, with no trailing newline.",
        )
    return None


# -- GitHub -------------------------------------------------------------------


def _is_secondary_rate_limit(response: httpx.Response) -> bool:
    """Whether a 403 means "slow down" rather than "this token is no good".

    GitHub's *primary* quota is identified by ``X-RateLimit-Remaining: 0``,
    which ``integrations/github/client.quota_spent`` already keys off. Its
    **secondary** (abuse) limits are a different thing: a 403 carrying
    ``Retry-After`` and a *non-zero* remaining count. Treating that as a
    definitive rejection is how pasting a perfectly valid PAT, while the
    shared corporate egress NAT happens to be under a secondary limit, would
    report "GitHub rejected that token" -- and, under store-then-verify, have
    deleted the good one.
    """
    if response.status_code not in (403, 429):
        return False
    if response.headers.get("Retry-After"):
        return True
    return "secondary rate limit" in response.text.lower()


def store_github(token: str, store: SecretStore | None = None) -> VerifyResult:
    """Check a pasted GitHub token against ``/user``, then store it if it holds.

    **Verified with a direct call, not through ``GitHubClient``**, for two
    independent reasons. ``GitHubClient.token()`` reads ``GITHUB_TOKEN`` /
    ``GH_TOKEN`` from the environment *before* the store, so with either set
    the check would authenticate the environment's token while the pasted
    garbage sat stored and the call reported success -- an injected store does
    not defeat that. And telling a secondary rate limit from a real rejection
    needs the response *headers*, which ``GitHubClient`` does not expose.
    """
    from ..integrations.github.client import CREDENTIAL_NAME

    credential = "github"
    if bad := _malformed(credential, token):
        return bad

    length, digest = _fingerprint(token)
    keep = store or SecretStore()

    def settle(verdict: Verdict, account: str = "", detail: str = "") -> VerifyResult:
        if verdict is not Verdict.REJECTED:
            keep.set(CREDENTIAL_NAME, token)
        return VerifyResult(
            credential=credential,
            verdict=verdict,
            length=length,
            sha256_12=digest,
            account=account,
            detail=detail,
        )

    try:
        response = httpx.get(
            f"{GITHUB_API}/user",
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "chief-of-staff",
                "Authorization": f"Bearer {token}",
            },
            verify=ssl_context(),
            timeout=_TIMEOUT_S,
        )
    except Exception as exc:
        # Could not ask. Storing is right: a network blip must never discard a
        # token that is actually fine. The type, never the message -- an
        # httpx error can quote the request it was building.
        return settle(
            Verdict.UNVERIFIED,
            detail=f"Stored, but the check call could not be made ({type(exc).__name__}).",
        )

    if response.status_code < 400:
        return settle(Verdict.VERIFIED, account=str(response.json().get("login", "")))

    if _is_secondary_rate_limit(response) or response.headers.get("X-RateLimit-Remaining") == "0":
        return settle(
            Verdict.UNVERIFIED,
            detail="Stored, but GitHub is rate-limiting this network, so it could not be checked.",
        )

    if response.status_code in (401, 403):
        return _rejected(
            credential,
            token,
            f"GitHub rejected that token (HTTP {response.status_code}).",
            remedy="Check the token has not expired, then paste it again.",
        )

    return settle(
        Verdict.UNVERIFIED,
        detail=f"Stored, but the check call returned HTTP {response.status_code}.",
    )


# -- Jira ---------------------------------------------------------------------


class _FixedStore:
    """A read-only ``SecretStore`` stand-in holding exactly the pasted value.

    This is what makes verify-before-store possible for Jira: ``JiraMCPClient``
    reads its credential through ``self._store.get(KEY)``, so handing it one of
    these checks the pasted value without the real store having been written.
    """

    def __init__(self, values: dict[str, str]) -> None:
        self._values = values

    def get(self, key: str) -> str | None:
        return self._values.get(key)


def basic_header(email: str, token: str) -> str:
    """The HTTP Basic ``Authorization`` value Atlassian Cloud wants.

    Built here and nowhere else -- specifically **not** in the frontend. A UI
    that base64s a credential has the assembled header in a JS string, in a
    React state tree and in whatever a devtools session or an error overlay
    happens to capture, and the user would have to understand that the thing
    they paste is not the thing that is sent. The wizard sends two plain
    fields; this turns them into a header.

    UTF-8 because RFC 7617 says so, and base64 of anything is printable ASCII,
    so the result always clears the header gate. That is exactly why each part
    is checked *before* this runs: a newline inside an email would otherwise
    be laundered into a well-formed header carrying a broken credential.
    """
    return "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode("ascii")


def token_header(token: str) -> str:
    """The ``Authorization`` value an on-prem Jira PAT wants.

    ``Token``, not ``Bearer``. Jira Server/DC personal access tokens are
    conventionally ``Bearer`` elsewhere, so this is a detail a reader would
    reasonably get wrong from prior knowledge -- and it is not a guess: at the
    ``xilinx_atlassian`` endpoint, ``Bearer`` with a valid PAT answers HTTP 401
    before Jira ever sees the request, while ``Token`` returns issues.

    Here rather than in the frontend for the same reason as ``basic_header``:
    the UI sends what the user pasted, and exactly one place turns it into a
    header. A wizard that prefixed the scheme itself would make the thing the
    user typed differ from the thing that is sent, which is the difference
    that makes a rejection impossible to reason about from the screen.

    Anything wanting a *different* scheme still has the ``value`` path, which
    takes a whole header value verbatim.
    """
    return f"Token {token}"


def store_jira(
    value: str = "",
    url: str = "",
    store: SecretStore | None = None,
    *,
    email: str = "",
    token: str = "",
    site: str = "",
) -> VerifyResult:
    """Check a Jira credential, then store it only if the server accepts it.

    Three shapes, because the two endpoints want different credentials and a
    third kind of caller wants neither assembled for them:

    * ``email`` + ``token`` -- Atlassian Cloud (``cloud_atlassian``, the
      default endpoint). Assembled into HTTP Basic by ``basic_header``.
    * ``token`` alone, with ``url`` -- an on-prem personal access token
      (``xilinx_atlassian``). Assembled into ``Token <pat>`` by
      ``token_header``.
    * ``value`` -- a whole ``Authorization`` header value, scheme included.
      The escape hatch for any server wanting something other than those two,
      and what the CLI's piped form sends.

    The ``email``/no-``email`` split is what distinguishes the first two, and
    it is unambiguous: a Cloud credential is meaningless without the account
    it belongs to, and an on-prem PAT has no email in it at all.

    Fingerprint the header value. For a direct Cloud connection, bind the
    customer site to the header in the same vault entry.
    """
    from ..connectors.jira import PROBE_JQL
    from ..errors import ConfigError
    from ..integrations.jira import cloud
    from ..integrations.jira.mcp_client import CREDENTIAL_NAME, DEFAULT_URL, URL_NAME, JiraMCPClient

    credential = "jira"

    if email or token:
        if value:
            return _rejected(
                credential,
                value,
                "Give either an email and API token, or a whole Authorization "
                "header value -- not both.",
                remedy="Clear whichever one you did not mean to send.",
            )
        # Every part, before assembly: base64 would otherwise turn a pasted
        # line break into a perfectly valid header holding a broken credential,
        # which fails at every call with nothing to point at. The on-prem shape
        # is not base64'd and so would not launder a newline the same way, but
        # it is checked on the same line for the same reason -- a header value
        # with a line break in it is not a header value.
        for part in (email, token) if email else (token,):
            if bad := _malformed(credential, part):
                return bad
        value = basic_header(email, token) if email else token_header(token)

    if bad := _malformed(credential, value):
        return bad
    # `_call` puts the credential in an `Authorization` header and sends it to
    # `self.url()` with no allowlist, so an endpoint taken from a request body
    # is a credential-redirection primitive: name a host, receive the header.
    # Requiring TLS is the floor -- it stops the credential crossing the wire
    # in cleartext and stops a plain-HTTP downgrade. It does **not** make an
    # arbitrary https host safe, which is why `url` stays optional and
    # unspecified callers keep the default rather than being asked for one.
    if url and not url.lower().startswith("https://"):
        return _rejected(
            credential,
            value,
            "A Jira endpoint must be an https:// URL.",
            remedy="Leave the endpoint blank to use the default.",
        )

    length, digest = _fingerprint(value)
    if value.startswith(cloud.PREFIX):
        return _rejected(credential, value, "Use the customer site, email and token fields.")
    if site:
        if url or not (email and token):
            return _rejected(
                credential, value, "Customer Jira Cloud requires a site, email and API token."
            )
        try:
            site = cloud.cloud_site(site)
        except ConfigError as exc:
            return _rejected(credential, value, str(exc))
        value = f"{cloud.PREFIX}{site} {value}"
    keep = store or SecretStore()
    probe = JiraMCPClient(
        store=_FixedStore({CREDENTIAL_NAME: value, **({URL_NAME: url} if url else {})})  # type: ignore[arg-type]
    )

    def settle(verdict: Verdict, account: str = "", detail: str = "") -> VerifyResult:
        if verdict is not Verdict.REJECTED:
            keep.set(CREDENTIAL_NAME, value)
            if url or (email and token and not site):
                keep.set(URL_NAME, url or DEFAULT_URL)
        return VerifyResult(
            credential=credential,
            verdict=verdict,
            length=length,
            sha256_12=digest,
            account=account,
            detail=detail,
        )

    try:
        probe.call_tool("jira_search", {"jql": PROBE_JQL, "limit": 1})
    except AuthError:
        # The *endpoint* refused the request outright, before Jira saw it.
        # Pasting again is a sensible thing to be told to do here, and only
        # here -- see the arm below for why it is not sensible in general.
        return _rejected(
            credential,
            value,
            "The Jira endpoint refused that credential.",
            remedy=(
                "Check the credential has not been revoked, then paste it again."
                if email or token
                else "Copy the whole Authorization header value, including the scheme."
            ),
        )
    except JiraToolError:
        # The credential got all the way to Jira, which then could not resolve
        # it to an account that may read anything. This is the live failure on
        # the default endpoint, and the copy that used to cover it -- "Jira
        # rejected that credential. Check the email matches the account the API
        # token was created on." -- is actively harmful: it accuses a credential
        # that is fine and sends the user to re-mint tokens forever against a
        # site where the account simply has no Jira entitlement. Report the
        # observation and name who can act on it.
        #
        # The exception's body is not quoted. It is Jira's own prose about an
        # identity it failed to resolve, which is the message class most likely
        # to name that identity -- and under HTTP Basic the email is half the
        # credential.
        if site:
            return _rejected(
                credential, value, "This account cannot read Jira projects on the selected site.",
                remedy="Ask the site administrator for Jira access and Browse Projects permission.",
            )
        return _rejected(
            credential,
            value,
            "The credential reached Jira, but Jira resolved it to no account with "
            "access, so nothing can be read with it. Nothing was stored.",
            remedy=(
                "Ask an Atlassian administrator whether this account has Jira access "
                "on that site. A different credential for the same account will not "
                "change this answer."
            ),
        )
    except Exception as exc:
        # The type, never the message. `UpstreamError` wraps h11's rejection of
        # a malformed header, and h11's message *is* the header value -- the
        # printable-ASCII gate above should make that unreachable, and this is
        # the second lock on the same door.
        if site:
            return _rejected(
                credential, value, "Could not verify the Jira Cloud site. Check its URL and retry."
            )
        return settle(
            Verdict.UNVERIFIED,
            detail=f"Stored, but the check call could not be made ({type(exc).__name__}).",
        )

    return settle(Verdict.VERIFIED, account=probe.url())


# -- Gateway --------------------------------------------------------------


def store_gateway_key(
    key: str,
    store: SecretStore | None = None,
    *,
    name: str = "",
    base_url: str = "",
    settings: Settings | None = None,
) -> VerifyResult:
    """Store a gateway key under its *name*, then register every provider on it.

    Store-then-register, not verify-then-store like ``store_github`` and
    ``store_jira`` above. Those two can ask the credential's own upstream
    "is this good?" without touching anything stateful; this one cannot --
    there is no bare verify endpoint, only an install/auth call, which *is*
    the act of telling Lemonade to use the key. So the order here is store,
    register, and roll back on an unambiguous rejection.

    ``name`` is a **key name, not a provider** -- the shared string from
    ``models.provider.KEY_NAME``, defaulting to this install's first
    (``amd-gateway``). That is the whole correction: a key used to be stored
    per provider, so pasting the one AMD subscription key filled in
    ``cloud.amdoai.key`` and left ``amdonprem`` with nothing, registered and
    serving zero models. One paste now registers every provider that uses
    that key (``providers_using``), and ``assert_providers`` decides which of
    the three registration calls each one needs -- a full install for the
    default, ``set_cloud_key`` for a secondary Lemonade already knows, and a
    fallback install for one it has never seen.

    A key nothing uses is refused rather than stored: a vault entry no
    provider reads is exactly the orphan this change is clearing.

    ``base_url`` is Lemonade's own address, never the gateway's -- see
    ``models/provider.py``'s docstring for what conflating them produces.
    When empty, it is resolved with ``sidecar.build_supervisor(settings)
    .find_existing()`` rather than anything in ``cli.py``: that function
    spawns a bundle and holds a Job Object handle, which this must never do
    on behalf of a route that only wants to know if one is already up.
    """
    from ..config import get_settings
    from ..models.provider import (
        assert_providers,
        env_var_name,
        key_names,
        migrate_key_names,
        providers_using,
    )
    from ..sidecar import build_supervisor

    credential = "gateway"
    if bad := _malformed(credential, key):
        return bad

    config = settings or get_settings()
    keep = store or SecretStore()
    migrate_key_names(keep, config)

    target = name or key_names(config)[0]
    serves = providers_using(target, config)
    length, digest = _fingerprint(key)

    def settled(**fields: Any) -> VerifyResult:
        return VerifyResult(credential=credential, length=length, sha256_12=digest, **fields)

    if not serves:
        return _rejected(
            credential,
            key,
            f"No provider uses a key called {target!r}.",
            remedy=f"Expected one of: {', '.join(key_names(config))}.",
        )

    entry = f"cloud.{target}.key"
    previous = keep.get(entry)
    keep.set(entry, key)

    url = base_url
    if not url:
        existing = build_supervisor(config).find_existing()
        url = existing.base_url if existing and existing.base_url else ""
    if not url:
        return settled(
            verdict=Verdict.UNVERIFIED,
            detail="Stored, but there is no reachable Lemonade to register it with.",
        )

    outcomes = assert_providers(
        url, config, keep, lemonade_key=keep.get("lemonade.api_key"), only=serves
    )
    working = [o for o in outcomes if o.usable]
    warnings = [
        o.registration.warning for o in outcomes if o.registration and o.registration.warning
    ]

    if working:
        # Reported per provider, because one key serving two surfaces can
        # genuinely half-land: on-prem reachable and the OpenAI surface
        # throttled, or the reverse. A single "verified" would hide that.
        account = ", ".join(
            f"{o.provider} ({o.registration.models_discovered} models)"
            for o in working
            if o.registration
        )
        stranded = [o.provider for o in outcomes if not o.usable]
        detail = "; ".join(warnings)
        if stranded:
            detail = (
                f"{detail + '; ' if detail else ''}"
                f"Nothing was discovered for {', '.join(stranded)}."
            )
        return settled(verdict=Verdict.VERIFIED, account=account, detail=detail)

    # A 404 says nothing about the key, only that this Lemonade has never
    # installed that provider. Rolling back would discard a key that is
    # plausibly fine the moment the provider is installed.
    unchecked = [o for o in outcomes if "not registered" in o.error]
    if unchecked:
        return settled(
            verdict=Verdict.UNVERIFIED,
            detail=(
                f"Stored, but {', '.join(o.provider for o in unchecked)} is not "
                "registered with Lemonade, so the key could not be checked."
            ),
        )
    failed = [o for o in outcomes if o.error]
    if failed:
        # The exception's *type*, never its message -- same rule as everywhere
        # else in this module. `ProviderOutcome.error` is built from
        # Lemonade's own response body, which is not credential material but
        # is not vetted for it either; `error_type` is the vetted half.
        types = ", ".join(dict.fromkeys(o.error_type for o in failed))
        return settled(
            verdict=Verdict.UNVERIFIED,
            detail=f"Stored, but the check call could not be made ({types}).",
        )

    if warnings:
        # An env var in lemond's own environment won, silently by design
        # (`models/provider.py`). The stored key is fine; it just is not the
        # one that is being used, which is worth saying and not a rejection.
        return settled(verdict=Verdict.UNVERIFIED, detail="; ".join(warnings))

    # Zero models, no warning, for every provider on this key: the key itself
    # is the only thing left to blame. Roll back rather than leave a key in
    # the vault that looks configured and serves nothing -- the same reasoning
    # `auth_gateway` used before this existed.
    if previous:
        keep.set(entry, previous)
    else:
        keep.delete(entry)
    return _rejected(
        credential,
        key,
        "That key resolved no models.",
        remedy=(
            "Check the key, or set "
            + " / ".join(env_var_name(p) for p in serves)
            + " in the environment Lemonade runs in."
        ),
    )


def forget_gateway_key(
    name: str = "", store: SecretStore | None = None, *, settings: Settings | None = None
) -> VerifyResult:
    """Delete a stored gateway key, from the vault **and** from Lemonade.

    **Two places hold this credential, and deleting one of them is not a
    removal.** The vault entry is what the onboarding screen reads; the copy
    Lemonade keeps in its own process is what actually serves cloud calls. An
    earlier version of this function cleared only the first and said so in its
    detail string, which produced the defect this now fixes: the screen
    reported "no key -- cloud-routed calls to this provider cannot land" while
    a sync routed to the gateway and completed normally. A status line that
    contradicts what the app does is worse than no status line.

    That version also recorded, as fact, that no endpoint existed to clear
    Lemonade's copy. It does -- see ``models/provider.clear_cloud_key``, which
    carries the measurement. The claim is retracted rather than quietly
    dropped, because it is the kind a reader would otherwise re-derive from
    the same wrong assumption.

    **A key from the environment is not ours to remove**, and the report says
    so rather than failing: ``LEMONADE_<PROVIDER>_API_KEY`` outranks everything
    here by Lemonade's own design, so a purge that left it standing has not
    actually stopped anything, and the only remedy is the user's shell.

    Deleting an absent key is not a failure: there is nothing wrong with
    asking to forget a credential that was never stored. ``Verdict`` gains no
    new member for it -- ``VERIFIED`` already means "this is the vault's
    current, intended state", which is true whether or not there was
    something to remove.

    ``name`` is a **key name, not a provider**, and the removal reaches every
    provider that key serves. Clearing one provider's runtime copy while the
    other kept serving from the same credential would be the vault-versus-
    Lemonade split above, one layer in: the screen would report the key gone
    while cloud calls still landed.
    """
    from ..config import get_settings
    from ..models.provider import (
        clear_cloud_key,
        env_var_name,
        key_names,
        migrate_key_names,
        providers_using,
    )
    from ..sidecar import build_supervisor

    credential = "gateway"
    config = settings or get_settings()
    keep = store or SecretStore()
    migrate_key_names(keep, config)

    target = name or key_names(config)[0]
    serves = providers_using(target, config)
    entry = f"cloud.{target}.key"
    previous = keep.get(entry)

    # Deleted before Lemonade is asked anything. The vault is the part we can
    # always make true, and a network call standing between the user's click
    # and the one guaranteed effect would mean an unreachable Lemonade left
    # the key stored as well as live.
    if previous is not None:
        keep.delete(entry)
    length, digest = _fingerprint(previous) if previous else (0, "")

    def settled(detail: str) -> VerifyResult:
        return VerifyResult(
            credential=credential,
            verdict=Verdict.VERIFIED,
            length=length,
            sha256_12=digest,
            detail=detail,
        )

    stored_note = "Removed." if previous is not None else f"Nothing was stored for {target}."

    existing = build_supervisor(config).find_existing()
    base_url = existing.base_url if existing and existing.base_url else ""
    if not base_url:
        # Nothing is running to hold a copy *right now*, but something may be
        # holding one we cannot see -- an instance on a port we do not probe,
        # or one started after this. Reported as unverified rather than
        # claimed as purged.
        return settled(
            f"{stored_note} No reachable Lemonade to clear its own copy from -- "
            "if one is running, restart it."
        )

    lemonade_key = keep.get("lemonade.api_key")
    pinned: list[str] = []
    refused: list[str] = []
    cleared: list[str] = []
    for provider in serves:
        result = clear_cloud_key(base_url, provider, lemonade_key=lemonade_key)
        if result.env_var_set:
            pinned.append(env_var_name(provider))
        elif result.detail:
            refused.append(f"{provider}: {result.detail}")
        elif result.cleared:
            cleared.append(provider)

    notes: list[str] = [stored_note]
    if cleared:
        notes.append(f"Lemonade's copy was cleared for {', '.join(cleared)}.")
    if pinned:
        notes.append(
            f"{', '.join(pinned)} is still set in Lemonade's environment and takes "
            "precedence, so that provider still has a key. Remove the variable and "
            "restart to finish."
        )
    if refused:
        notes.append(f"Lemonade's own copy was not cleared -- {'; '.join(refused)}")
    if not cleared and not pinned and not refused:
        notes.append(f"Lemonade was holding no key for {', '.join(serves) or target}.")
    return settled(" ".join(notes))
