# -*- coding: utf-8 -*-
"""aws_zombie_quick_check のローカル自動検証ユニットテスト（標準 unittest 完結）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import aws_zombie_quick_check as qc  # noqa: E402


class FakeClientError(Exception):
    """botocore.exceptions.ClientError 互換の簡易例外モック。"""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.error_code = code
        self.response = {"Error": {"Code": code, "Message": message or code}}


class EndpointConnectionError(Exception):
    """botocore.exceptions.EndpointConnectionError と同名の簡易例外モック。"""


class _StubClient:
    """メソッド名に応じたスタブ応答または例外を返す汎用モッククライアント。"""

    def __init__(self, handlers: dict[str, object]) -> None:
        self._handlers = handlers

    def __getattr__(self, name: str):
        if name not in self._handlers:
            raise AttributeError(name)
        target = self._handlers[name]

        def _fn(**kwargs):
            if isinstance(target, Exception):
                raise target
            if callable(target):
                return target(**kwargs)
            return target

        return _fn


class _StubSession:
    """サービス名・リージョン名に応じてクライアントを返すセッションモック。"""

    def __init__(self, clients: dict[tuple[str, str], _StubClient], regions: list[str] | None = None) -> None:
        self._clients = clients
        self._regions = regions or ["ap-northeast-1"]
        self.region_name = self._regions[0]

    def client(self, service_name: str, region_name: str = "ap-northeast-1"):
        key = (service_name, region_name)
        if key in self._clients:
            return self._clients[key]
        fallback_key = (service_name, "*")
        if fallback_key in self._clients:
            return self._clients[fallback_key]
        return _StubClient({})


class QuickCheckTests(unittest.TestCase):
    """GitHub 無料 Lite 版の機能・境界・安全性・機密非混入テスト群。"""

    def test_demo_mode_covers_all_5_services_and_exits_zero(self) -> None:
        """--demo 実行で 5 サービスすべてが含まれ終了コード 0 になること。"""
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = qc.main(["--demo"])
        self.assertEqual(code, 0)
        out = buf.getvalue()
        for svc in qc.SUPPORTED_SERVICES:
            self.assertIn(svc, out)
        self.assertIn("検出件数          : 6 件", out)
        self.assertIn("BOOTH 完全版", out)

    def test_services_resolution_and_validation(self) -> None:
        """--services の正規化・重複排除・不正キー拒否が正しく動作すること。"""
        self.assertEqual(qc.resolve_services("NAT, eip, nat"), ["nat", "eip"])
        with self.assertRaises(ValueError):
            qc.resolve_services("rds")

        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
            code = qc.main(["--services", "unknown_svc"])
        self.assertEqual(code, 2)
        self.assertIn("未対応のサービスキー", err_buf.getvalue())

    def test_invalid_numeric_arguments_rejected(self) -> None:
        """負値・ゼロの閾値オプションを終了コード 2 で拒否すること。"""
        for argv in (["--idle-days", "0"], ["--snapshot-age-days", "-1"], ["--fx-rate", "0"]):
            err_buf = io.StringIO()
            with redirect_stderr(err_buf):
                code = qc.main(argv)
            self.assertEqual(code, 2)

    def test_eip_detects_only_unassociated_eips(self) -> None:
        """eip チェックは未紐付け EIP のみ検知し、使用中 EIP は検知しないこと（Lite 境界）。"""
        ec2 = _StubClient(
            {
                "describe_addresses": {
                    "Addresses": [
                        {"AllocationId": "eipalloc-free", "PublicIp": "198.51.100.10", "Tags": [{"Key": "Name", "Value": "unused-ip"}]},
                        {"AllocationId": "eipalloc-used1", "PublicIp": "198.51.100.11", "AssociationId": "eipassoc-1"},
                        {"AllocationId": "eipalloc-used2", "PublicIp": "198.51.100.12", "InstanceId": "i-123"},
                        {"AllocationId": "eipalloc-used3", "PublicIp": "198.51.100.13", "NetworkInterfaceId": "eni-123"},
                    ]
                }
            }
        )
        session = _StubSession({("ec2", "ap-northeast-1"): ec2})
        findings = qc.check_eip(session, "ap-northeast-1", qc.QuickCheckConfig())
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].resource_id, "eipalloc-free")
        self.assertEqual(findings[0].rule_id, "eip.unassociated")
        self.assertEqual(findings[0].monthly_cost_usd, 3.60)

    def test_ebs_detects_unattached_and_calculates_cost_by_type(self) -> None:
        """ebs チェックが未アタッチのみ検知し種別別コスト・重要度を正しく算出すること。"""
        now = datetime.now(timezone.utc)
        ec2 = _StubClient(
            {
                "describe_volumes": {
                    "Volumes": [
                        {
                            "VolumeId": "vol-large-gp3",
                            "State": "available",
                            "Attachments": [],
                            "Size": 150,
                            "VolumeType": "gp3",
                            "CreateTime": now - timedelta(days=40),
                        },
                        {
                            "VolumeId": "vol-small-gp2",
                            "State": "available",
                            "Attachments": [],
                            "Size": 10,
                            "VolumeType": "gp2",
                            "CreateTime": now - timedelta(days=5),
                        },
                        {
                            "VolumeId": "vol-attached",
                            "State": "available",
                            "Attachments": [{"InstanceId": "i-1"}],
                            "Size": 50,
                            "VolumeType": "gp3",
                        },
                    ]
                }
            }
        )
        session = _StubSession({("ec2", "ap-northeast-1"): ec2})
        findings = qc.check_ebs(session, "ap-northeast-1", qc.QuickCheckConfig())
        self.assertEqual([f.resource_id for f in findings], ["vol-large-gp3", "vol-small-gp2"])
        self.assertEqual(findings[0].monthly_cost_usd, 12.00)
        self.assertEqual(findings[0].severity, "High")
        self.assertEqual(findings[1].monthly_cost_usd, 1.00)
        self.assertEqual(findings[1].severity, "Medium")

    def test_snapshots_detects_only_orphan_older_than_threshold(self) -> None:
        """snapshots チェックが孤立かつ閾値超のスナップショットのみ検知すること。"""
        now = datetime.now(timezone.utc)
        ec2 = _StubClient(
            {
                "describe_snapshots": {
                    "Snapshots": [
                        {
                            "SnapshotId": "snap-orphan-old",
                            "VolumeId": "vol-deleted",
                            "VolumeSize": 100,
                            "StartTime": now - timedelta(days=120),
                        },
                        {
                            "SnapshotId": "snap-has-volume",
                            "VolumeId": "vol-alive",
                            "VolumeSize": 100,
                            "StartTime": now - timedelta(days=120),
                        },
                        {
                            "SnapshotId": "snap-in-ami",
                            "VolumeId": "vol-deleted2",
                            "VolumeSize": 100,
                            "StartTime": now - timedelta(days=120),
                        },
                        {
                            "SnapshotId": "snap-recent",
                            "VolumeId": "vol-deleted3",
                            "VolumeSize": 100,
                            "StartTime": now - timedelta(days=15),
                        },
                    ]
                },
                "describe_volumes": {"Volumes": [{"VolumeId": "vol-alive"}]},
                "describe_images": {
                    "Images": [{"ImageId": "ami-1", "BlockDeviceMappings": [{"Ebs": {"SnapshotId": "snap-in-ami"}}]}]
                },
            }
        )
        session = _StubSession({("ec2", "ap-northeast-1"): ec2})
        findings = qc.check_snapshots(session, "ap-northeast-1", qc.QuickCheckConfig(snapshot_age_days=90))
        self.assertEqual([f.resource_id for f in findings], ["snap-orphan-old"])
        self.assertEqual(findings[0].monthly_cost_usd, 5.00)

    def test_logs_detects_only_never_expire_groups(self) -> None:
        """logs チェックが保持期限未設定グループのみ検知すること。"""
        logs = _StubClient(
            {
                "describe_log_groups": {
                    "logGroups": [
                        {"logGroupName": "/aws/lambda/no-retention", "storedBytes": 12 * (1024**3)},
                        {"logGroupName": "/aws/lambda/empty-no-ret", "storedBytes": 0},
                        {"logGroupName": "/aws/lambda/with-retention", "retentionInDays": 30, "storedBytes": 5 * (1024**3)},
                    ]
                }
            }
        )
        session = _StubSession({("logs", "ap-northeast-1"): logs})
        findings = qc.check_logs(session, "ap-northeast-1", qc.QuickCheckConfig())
        self.assertEqual([f.resource_id for f in findings], ["/aws/lambda/no-retention", "/aws/lambda/empty-no-ret"])
        self.assertEqual(findings[0].severity, "Medium")
        self.assertEqual(findings[1].monthly_cost_usd, 0.0)

    def test_nat_detects_idle_available_only_and_uses_region_rate(self) -> None:
        """nat チェックが available かつ 0 バイト通信のみ検知し東京/他リージョン単価を分けること。"""
        def _cw_handler(**kwargs):
            dims = kwargs["MetricDataQueries"][0]["MetricStat"]["Metric"]["Dimensions"]
            nat_id = dims[0]["Value"]
            vals = [0.0] if nat_id == "nat-idle" else [1024.0]
            return {"MetricDataResults": [{"Id": "m1", "Values": vals}]}

        ec2 = _StubClient(
            {
                "describe_nat_gateways": {
                    "NatGateways": [
                        {"NatGatewayId": "nat-idle", "State": "available"},
                        {"NatGatewayId": "nat-active", "State": "available"},
                        {"NatGatewayId": "nat-deleted", "State": "deleted"},
                    ]
                }
            }
        )
        cw = _StubClient({"get_metric_data": _cw_handler})
        session = _StubSession(
            {
                ("ec2", "ap-northeast-1"): ec2,
                ("cloudwatch", "ap-northeast-1"): cw,
                ("ec2", "us-east-1"): ec2,
                ("cloudwatch", "us-east-1"): cw,
            }
        )
        tokyo = qc.check_nat(session, "ap-northeast-1", qc.QuickCheckConfig())
        virginia = qc.check_nat(session, "us-east-1", qc.QuickCheckConfig())
        self.assertEqual([f.resource_id for f in tokyo], ["nat-idle"])
        self.assertEqual(tokyo[0].monthly_cost_usd, 44.64)
        self.assertEqual([f.resource_id for f in virginia], ["nat-idle"])
        self.assertEqual(virginia[0].monthly_cost_usd, 32.40)

    def test_pagination_collects_multiple_pages(self) -> None:
        """_call_paginated が NextToken を辿って全ページ分を結合すること。"""
        def _paged_eip(**kwargs):
            if kwargs.get("NextToken") == "page2":
                return {"Addresses": [{"AllocationId": "eipalloc-p2", "PublicIp": "198.51.100.2"}]}
            return {
                "Addresses": [{"AllocationId": "eipalloc-p1", "PublicIp": "198.51.100.1"}],
                "NextToken": "page2",
            }

        ec2 = _StubClient({"describe_addresses": _paged_eip})
        session = _StubSession({("ec2", "ap-northeast-1"): ec2})
        findings = qc.check_eip(session, "ap-northeast-1", qc.QuickCheckConfig())
        self.assertEqual([f.resource_id for f in findings], ["eipalloc-p1", "eipalloc-p2"])

    def test_access_denied_and_unsupported_region_classified_separately(self) -> None:
        """権限不足とリージョン非対応が混同されず他サービス走査が継続すること。"""
        ec2_denied = _StubClient({"describe_addresses": FakeClientError("AccessDeniedException", "not authorized")})
        logs_unsupported = _StubClient({"describe_log_groups": EndpointConnectionError("Could not connect to the endpoint URL")})
        ec2_ok = _StubClient({"describe_volumes": {"Volumes": []}, "describe_snapshots": {"Snapshots": []}, "describe_images": {"Images": []}, "describe_nat_gateways": {"NatGateways": []}})
        cw_ok = _StubClient({"get_metric_data": {"MetricDataResults": []}})

        # ec2_denied と ec2_ok を分けるため service_key 単位に検証
        session = _StubSession(
            {
                ("ec2", "ap-northeast-1"): ec2_denied,
                ("logs", "ap-northeast-1"): logs_unsupported,
                ("cloudwatch", "ap-northeast-1"): cw_ok,
            }
        )
        cfg = qc.QuickCheckConfig(selected_services=["eip", "logs"], regions=["ap-northeast-1"])
        report = qc.run_quick_check(cfg, session=session)
        statuses = {r.service_key: r.status for r in report.check_records}
        self.assertEqual(statuses["eip"], qc.CHECK_STATUS_ACCESS_DENIED)
        self.assertEqual(statuses["logs"], qc.CHECK_STATUS_UNSUPPORTED_REGION)

        # OptInRequired も unsupported_region 扱い
        self.assertEqual(
            qc.classify_boto_error(FakeClientError("OptInRequired", "Region not opted in")),
            qc.CHECK_STATUS_UNSUPPORTED_REGION,
        )
        # ec2_ok のみでの正常確認
        ok_session = _StubSession({("ec2", "ap-northeast-1"): ec2_ok, ("cloudwatch", "ap-northeast-1"): cw_ok})
        ok_report = qc.run_quick_check(qc.QuickCheckConfig(selected_services=["ebs"], regions=["ap-northeast-1"]), session=ok_session)
        self.assertEqual(ok_report.check_records[0].status, qc.CHECK_STATUS_CHECKED)

    def test_json_out_writes_valid_utf8_schema(self) -> None:
        """--json-out で必須キーを含む有効な UTF-8 JSON が出力されること。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = Path(tmpdir) / "nested" / "report.json"
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = qc.main(["--demo", "--json-out", str(out_file), "--no-pro-notice"])
            self.assertEqual(code, 0)
            self.assertTrue(out_file.is_file())
            data = json.loads(out_file.read_text(encoding="utf-8"))
            for key in ("generated_at", "mode", "scanned_regions", "selected_services", "summary", "findings", "check_records"):
                self.assertIn(key, data)
            self.assertEqual(data["summary"]["findings_count"], 6)

    def test_no_pro_notice_flag_hides_footer(self) -> None:
        """--no-pro-notice 指定時は Pro 完全版案内が出力されないこと。"""
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = qc.main(["--demo", "--no-pro-notice"])
        self.assertEqual(code, 0)
        self.assertNotIn("BOOTH 完全版", buf.getvalue())

    def test_iam_policy_has_exactly_8_readonly_actions(self) -> None:
        """最小権限 IAM JSON が有効で 8 個の ReadOnly アクションのみを含むこと。"""
        policy_path = REPO_ROOT / "iam" / "readonly_5services_policy.json"
        policy = json.loads(policy_path.read_text(encoding="utf-8"))
        actions = policy["Statement"][0]["Action"]
        self.assertEqual(len(actions), 8)
        forbidden_prefixes = ("delete", "put", "create", "terminate", "release", "modify", "update", "attach", "detach")
        for action in actions:
            op = action.split(":", 1)[1].lower()
            self.assertFalse(op.startswith(forbidden_prefixes), f"破壊的操作が含まれています: {action}")

    def test_regions_override_and_fx_rate_in_demo_mode(self) -> None:
        """--regions と --fx-rate の指定がデモ診断の走査対象と円換算に反映されること。"""
        cfg = qc.QuickCheckConfig(
            selected_services=["nat", "ebs"],
            regions=["ap-northeast-1"],
            fx_rate=160.0,
            demo=True,
        )
        report = qc.run_quick_check(cfg)
        self.assertEqual(report.scanned_regions, ["ap-northeast-1"])
        data = report.to_dict()
        # ap-northeast-1 の nat (44.64) + ebs (12.00) = 56.64 USD * 160 = 9062 円
        self.assertEqual(data["summary"]["findings_count"], 2)
        self.assertEqual(data["summary"]["total_monthly_cost_usd"], 56.64)
        self.assertEqual(data["summary"]["total_monthly_cost_jpy"], 9062)

    def test_repository_contains_no_sensitive_account_ids_or_local_paths(self) -> None:
        """公開用ファイルに 12 桁アカウント ID 相当やローカル絶対パスが含まれないこと。"""
        targets = [
            REPO_ROOT / "aws_zombie_quick_check.py",
            REPO_ROOT / "README.md",
            REPO_ROOT / "SECURITY.md",
            REPO_ROOT / "LICENSE",
            REPO_ROOT / ".gitignore",
            REPO_ROOT / "iam" / "readonly_5services_policy.json",
            REPO_ROOT / ".github" / "workflows" / "ci.yml",
        ]
        account_id_re = re.compile(r"(?<!\d)\d{12}(?!\d)")
        local_path_markers = ("C:\\Users", "c:\\Project", "C:/Users", "c:/Project")
        for path in targets:
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(account_id_re.search(text), f"12桁数字が検出されました: {path}")
            for marker in local_path_markers:
                self.assertNotIn(marker, text, f"ローカルパスが検出されました: {path}")


if __name__ == "__main__":
    unittest.main()
