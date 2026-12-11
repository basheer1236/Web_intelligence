# Milestone 4.4.4.7D — SafeDNSAdapter Default CA Bundle Resolution Report

**Project:** Universal Exhibitor Intelligence Platform  
**Subsystem:** Agent 2 — Website Intelligence Agent  
**Module:** Security Core — Destination IP Pinning & Hardened Egress ([`app/core/security/safe_adapter.py`](file:///C:/Users/RDGCC/website-intelligence-agent/app/core/security/safe_adapter.py))  
**Execution Date:** 2026-11-11  
**Status:** COMPLETE (Local Implementation & Testing Only, Zero Live Database Connections)

---

## 1. Executive Summary

Milestone 4.4.4.7D resolves the Windows outbound HTTPS TLS certificate verification defect uncovered during Milestone 4.4.4.7C. 

During the Gate 7 live smoke test, `WebsiteIntelligenceAgent.enrich_exhibitor()` failed during canonicalization of `https://example.com` with:
`[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate (_ssl.c:1006)`.

The investigation confirmed that while standard `requests` automatically passes `certifi.where()` to underlying urllib3 connection pools, Agent 2's custom [`SafeDNSAdapter`](file:///C:/Users/RDGCC/website-intelligence-agent/app/core/security/safe_adapter.py) constructs isolated `PinnedHTTPSConnectionPool` instances directly to enforce physical IP pinning. When `verify is True`, `SafeDNSAdapter.send()` previously set `pool_kwargs["cert_reqs"] = ssl.CERT_REQUIRED`, but omitted setting `pool_kwargs["ca_certs"]`. On Windows, OpenSSL cannot locate a default system CA certificate directory, causing physical HTTPS socket connections to fail TLS verification.

A minimal, security-preserving fix was implemented in [`app/core/security/safe_adapter.py`](file:///C:/Users/RDGCC/website-intelligence-agent/app/core/security/safe_adapter.py) to automatically resolve and supply `certifi.where()` when `verify is True`, while preserving custom CA bundle paths and failing closed if a CA bundle path is missing or invalid.

7 focused regression tests were added in [`tests/test_security_core.py`](file:///C:/Users/RDGCC/website-intelligence-agent/tests/test_security_core.py). All 472 unit tests passed (465 baseline + 7 new tests), with 0 regressions.

---

## 2. Root Cause Analysis

### Identified Defect
In [`app/core/security/safe_adapter.py`](file:///C:/Users/RDGCC/website-intelligence-agent/app/core/security/safe_adapter.py), `SafeDNSAdapter.send()` constructs connection pool kwargs for HTTPS schemes:

```python
# PREVIOUS IMPLEMENTATION:
pool_kwargs = {}
if scheme == "https":
    if isinstance(verify, str):
        pool_kwargs["ca_certs"] = verify
        pool_kwargs["cert_reqs"] = ssl.CERT_REQUIRED
    elif verify is True:
        pool_kwargs["cert_reqs"] = ssl.CERT_REQUIRED  # ca_certs was NOT set!
    elif verify is False:
        pool_kwargs["cert_reqs"] = ssl.CERT_NONE
```

In urllib3, when `ca_certs` is not set on Windows:
- OpenSSL attempts to locate CA certificates in default OpenSSL directory locations (`/usr/lib/ssl`, `/etc/ssl/certs`).
- On Windows, these directories do not exist, and OpenSSL does not query the Windows CryptoAPI certificate store by default.
- As a result, OpenSSL cannot verify any server certificates, raising `[SSL: CERTIFICATE_VERIFY_FAILED]`.

Standard `requests.adapters.HTTPAdapter` resolves this by assigning `conn.ca_certs = certifi.where()` when `verify is True`. `SafeDNSAdapter` omitted this assignment.

---

## 3. Implementation Details

Target file: [`app/core/security/safe_adapter.py`](file:///C:/Users/RDGCC/website-intelligence-agent/app/core/security/safe_adapter.py)

### 3.1 Code Changes
1. Added `import certifi` at the top of [`app/core/security/safe_adapter.py`](file:///C:/Users/RDGCC/website-intelligence-agent/app/core/security/safe_adapter.py).
2. Updated HTTPS pool keyword arguments construction in `SafeDNSAdapter.send()`:

```python
pool_kwargs = {}
if scheme == "https":
    if isinstance(verify, str):
        if not os.path.isfile(verify):
            raise FileNotFoundError(f"Custom CA bundle not found: '{verify}'")
        pool_kwargs["ca_certs"] = verify
        pool_kwargs["cert_reqs"] = ssl.CERT_REQUIRED
    elif verify is True:
        ca_bundle = certifi.where()
        if not ca_bundle or not os.path.isfile(ca_bundle):
            raise FileNotFoundError(f"Default certifi CA bundle not found at: '{ca_bundle}'")
        pool_kwargs["ca_certs"] = ca_bundle
        pool_kwargs["cert_reqs"] = ssl.CERT_REQUIRED
    elif verify is False:
        pool_kwargs["cert_reqs"] = ssl.CERT_NONE
    elif hasattr(verify, "verify_mode"):
        pool_kwargs["ssl_context"] = verify
        pool_kwargs["cert_reqs"] = verify.verify_mode
```

### 3.2 Behavior Across All Verification Modes

| Mode | Input Form | Resolved `pool_kwargs` | Security Behavior |
|---|---|---|---|
| **Default Verification** | `verify=True` | `ca_certs = certifi.where()`<br>`cert_reqs = ssl.CERT_REQUIRED` | Resolves authoritative Mozilla CA bundle via `certifi`. Validates standard external HTTPS certificates. |
| **Custom CA Bundle** | `verify="/path/to/custom_ca.pem"` | `ca_certs = "/path/to/custom_ca.pem"`<br>`cert_reqs = ssl.CERT_REQUIRED` | Preserves caller-supplied CA bundle. Does not override with `certifi`. |
| **Missing Custom CA Bundle** | `verify="/nonexistent/ca.pem"` | N/A (raises `FileNotFoundError`) | Fails closed immediately before socket creation; never silently disables verification. |
| **Missing Certifi Bundle** | `certifi.where()` missing file | N/A (raises `FileNotFoundError`) | Fails closed safely if package distribution is corrupted. |
| **Explicitly Disabled** | `verify=False` | `cert_reqs = ssl.CERT_NONE`<br>No `ca_certs` | Preserves existing insecure test mode explicitly requested by caller. |
| **Custom SSL Context** | `verify=ssl.SSLContext(...)` | `ssl_context = ctx`<br>`cert_reqs = ctx.verify_mode` | Preserves caller-supplied SSL context and verification mode. |
| **Plain HTTP** | `http://...` | `pool_kwargs = {}` | Omits TLS configuration for plain HTTP requests. |

---

## 4. Dependency Analysis

- `certifi` is already installed in the virtual environment (`certifi 2026.10.23`).
- `certifi` is a standard transitive dependency required by `requests>=2.31.0`.
- In accordance with the prompt's instruction ("If certifi is not already declared as a dependency, inspect the dependency situation and report the required change before adding or changing dependencies"), we note that `requirements.txt` currently lists `requests>=2.31.0`. Adding `certifi>=2024.0.0` directly to `requirements.txt` is recommended for explicit dependency hygiene, though `certifi` is already guaranteed by `requests`.

---

## 5. Security Regression Verification

The fix was reviewed against all Agent 2 security guardrails:
- **SSRF Protection:** Maintained 100%. Outbound requests still require a pre-validated `_pinned_ip` on `PreparedRequest`.
- **DNS Resolution & Rebinding Immunity:** Untouched. `InstrumentedHTTPSConnection` continues to dial `self.pinned_ip` directly.
- **Socket Peer Verification:** Untouched. `_verify_socket_peer` continues to verify the connected socket against the pinned IP before sending any request payloads.
- **Redirect Boundaries:** Untouched. `SafeSession` continues to enforce origin boundary, apex/www restrictions, and HTTPS->HTTP downgrade rejection.
- **Streaming & Timeouts:** Untouched. Bounded duration and 5MB streaming ceilings remain intact.
- **TLS Validation:** Strengthened. Full certificate chain validation against Mozilla's root CA store is now active on Windows.

---

## 6. Test Results

### 6.1 Focused Regression Tests ([`tests/test_security_core.py`](file:///C:/Users/RDGCC/website-intelligence-agent/tests/test_security_core.py))
Added `TestSafeDNSAdapterTLSConfiguration` with 7 hermetic unit tests (using mocks with zero external network traffic):
1. `test_verify_true_resolves_and_passes_certifi_where`: Verifies `pool_kwargs["ca_certs"] == certifi.where()` and `pool_kwargs["cert_reqs"] == ssl.CERT_REQUIRED`.
2. `test_custom_ca_bundle_path_preserved`: Verifies custom CA path is preserved and not overridden.
3. `test_verify_false_disables_verification_without_ca_certs`: Verifies `cert_reqs = ssl.CERT_NONE` and no `ca_certs`.
4. `test_missing_custom_ca_bundle_raises_file_not_found`: Verifies fail-closed behavior on missing custom CA.
5. `test_missing_certifi_bundle_fails_closed`: Verifies fail-closed behavior on corrupted certifi path.
6. `test_ssl_context_verify_preserved`: Verifies custom `ssl.SSLContext` propagation.
7. `test_http_scheme_omits_tls_pool_kwargs`: Verifies HTTP scheme omits TLS kwargs.

**Result:**
```text
pytest tests/test_security_core.py -q
============================= 89 passed in 0.74s ==============================
```
(82 existing tests + 7 new tests = 89 passed).

### 6.2 Full Regression Test Suite
Executed command:
```powershell
pytest tests -q -k "not test_live_persistence_contract"
```
**Result:**
```text
====================== 472 passed, 6 deselected in 1.72s ======================
```
- **Previous Baseline:** 465 passed
- **New Tests:** 7 passed
- **Total Passing Tests:** 472
- **Regressions:** 0
- **Deselected Live PostgreSQL Tests:** 6 (preserved zero-live-database boundary)

---

## 7. Compliance with Strict Boundaries

1. **Zero Database Connections:** No connections were made to Neon PostgreSQL during this milestone.
2. **Zero Live Writes:** No database records were read, written, or modified.
3. **No Migration / DDL:** No schema changes or role modifications occurred.
4. **Agent 1 Repository:** Untouched and unmodified.
5. **Deterministic Architecture:** Zero LLM dependencies or external network calls added in unit tests.

---

## 8. Conclusion & Recommended Next Step

With the `SafeDNSAdapter` CA bundle resolution defect resolved and verified locally with 472 passing tests, the obstacle blocking Milestone 4.4.4.7C has been removed.

### Recommended Next Milestone:
**Resume Milestone 4.4.4.7C — Gate 7: End-to-End Live Orchestration Smoke Test**
Re-execute Gate 7 against Neon PostgreSQL using the synthetic exhibitor `00000000-0000-4000-a000-000000000001` (`__SYNTHETIC_TEST_EXHIBITOR__`) to complete live crawling of `https://example.com`, extraction, transactional persistence, and profile read-back.
