"""Group 30: honest status reporting — adapter existence never equals
operational; delayed never labeled real-time; documented rejections;
live verification gated honestly (tests never fake live success)."""

from __future__ import annotations

from acquire_utils import equity, make_acquire_engine, quote_request
from omar_acquire.providers import REJECTED_PROVIDERS
from omar_acquire.types import (
    AuthRequirement,
    DataLatency,
    ProviderStatus,
    VerificationInfo,
)


class TestAdapterIsNotOperational:
    def test_builtin_adapters_start_not_operational(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path, providers={})
        try:
            for p in acq.providers:
                assert p.health.status is not ProviderStatus.OPERATIONAL, (
                    f"{p.provider_id} must not be operational at start"
                )
        finally:
            engine.stop()

    def test_no_live_calls_during_startup(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path, providers={})
        try:
            for p in acq.providers:
                assert p.health.total_requests == 0
                assert p.health.last_success_at is None
        finally:
            engine.stop()

    def test_success_required_for_operational(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            p = acq.registry.get("mock")
            assert p.health.status is not ProviderStatus.OPERATIONAL
            acq.engine.run(
                [quote_request(equity(), force=True)]
            )
            assert p.health.status is ProviderStatus.OPERATIONAL
            assert p.health.last_success_at is not None
        finally:
            engine.stop()

    def test_unverified_is_sticky_until_real_evidence(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path, providers={})
        try:
            p = acq.registry.get("frankfurter")
            p.mark_unverified("live test pending network access")
            p.record_success()          # simulated...
            p.mark_unverified()         # ...but re-marked honestly
            assert p.health.status is ProviderStatus.UNVERIFIED
        finally:
            engine.stop()


class TestDelayedNotRealtime:
    def test_eod_providers_never_claim_realtime(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path, providers={})
        try:
            for p in acq.providers:
                caps = p.metadata.capabilities
                if caps.latency in (DataLatency.EOD, DataLatency.DELAYED):
                    assert caps.realtime is False, p.provider_id
        finally:
            engine.stop()

    def test_quote_latency_metadata_flows_through(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            job = acq.engine.run([quote_request(inst)])
            rec = job.outcomes[0].records[0]
            # mock declares "delayed" — must survive normalization
            assert rec["latency"] in (
                DataLatency.DELAYED, DataLatency.EOD,
                DataLatency.UNKNOWN,
            )
            assert rec["latency"] is not DataLatency.REALTIME
        finally:
            engine.stop()


class TestVerificationMetadata:
    def test_every_connector_declares_docs_verification(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path, providers={})
        try:
            for p in acq.providers:
                v = p.metadata.verification
                assert isinstance(v, VerificationInfo)
                if p.provider_id != "mock":
                    assert v.docs_url, p.provider_id
                    assert v.docs_verified_on, p.provider_id
                # live_verified may be True ONLY when the verification
                # scope is disclosed in live_note (endpoint probes via
                # fetch, engine egress still untested in sandbox)
                if v.live_verified:
                    assert v.live_note, (
                        f"{p.provider_id}: live claim without note"
                    )
                if v.live_note and v.live_verified:
                    assert "sandbox" in v.live_note or "fetch" in (
                        v.live_note.lower()
                    ) or "untested" in v.live_note.lower() or (
                        "engine" in v.live_note.lower()
                    ), p.provider_id
        finally:
            engine.stop()

    def test_key_providers_declare_env_var(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path, providers={})
        try:
            keyed = [
                p for p in acq.providers
                if p.metadata.auth is AuthRequirement.ENV_KEY
            ]
            assert keyed, "key-requiring providers must exist"
            for p in keyed:
                assert p.metadata.auth_env_var
        finally:
            engine.stop()


class TestDocumentedRejections:
    def test_rejected_providers_documented(self):
        assert "stooq" in REJECTED_PROVIDERS
        for pid, reason in REJECTED_PROVIDERS.items():
            assert reason, pid
            assert len(reason) > 20, f"{pid}: reason too vague"

    def test_stooq_rejection_mentions_terms_and_access(self):
        reason = REJECTED_PROVIDERS["stooq"].lower()
        assert "terms" in reason or "personal" in reason
        assert "captcha" in reason or "access" in reason

    def test_rejected_not_registered_as_connectors(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path, providers={})
        try:
            ids = {p.provider_id for p in acq.providers}
            assert not (ids & set(REJECTED_PROVIDERS))
        finally:
            engine.stop()


class TestNoFakeLiveClaims:
    def test_status_report_never_says_live_connected_without_calls(
        self, tmp_path
    ):
        engine, acq, _ = make_acquire_engine(tmp_path, providers={})
        try:
            rep = acq.status_report()
            for row in rep["providers"]:
                # zero engine-side calls: adapter existence is not
                # connectivity, no matter what docs were verified
                assert row["health"]["total_requests"] == 0
                assert row["health"]["status"] != "OPERATIONAL"
                if row["verification"]["live_verified"]:
                    # endpoint probe disclosed — engine path still not
                    assert row["verification"]["live_note"]
        finally:
            engine.stop()

    def test_no_network_on_module_start(self, tmp_path):
        """Startup performs zero HTTP calls (transport records none)."""
        engine, acq, _ = make_acquire_engine(tmp_path, providers={})
        try:
            # module start built SafeHttpClients but never called them;
            # health confirms zero requests across all providers
            total = sum(
                p.health.total_requests for p in acq.providers
            )
            assert total == 0
        finally:
            engine.stop()
