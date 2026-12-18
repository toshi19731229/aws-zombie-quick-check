# -*- coding: utf-8 -*-
"""AWS 放置課金・定番 5 サービス クイック診断スクリプト（GitHub 無料 Lite 版）。

Python 3.9+ 標準ライブラリおよび Boto3 のみを使用し、100% ReadOnly 権限で
放置されやすい定番 5 サービス（eip / ebs / snapshots / logs / nat）を全リージョン走査する。
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys
from typing import Any, Callable, Optional

# ==============================================================================
# 定数・サービス定義（Lite 版：定番 5 サービス限定）
# ==============================================================================

SUPPORTED_SERVICES: tuple[str, ...] = ("eip", "ebs", "snapshots", "logs", "nat")

CHECK_STATUS_CHECKED: str = "checked"
CHECK_STATUS_ACCESS_DENIED: str = "skipped_access_denied"
CHECK_STATUS_UNSUPPORTED_REGION: str = "skipped_unsupported_region"
CHECK_STATUS_ERROR: str = "error"

SERVICE_META: dict[str, dict[str, str]] = {
    "eip": {
        "name": "Elastic IP (未紐付け)",
        "rule_id": "eip.unassociated",
        "cost_certainty": "確定値",
    },
    "ebs": {
        "name": "EBS ボリューム (未アタッチ)",
        "rule_id": "ebs.unattached",
        "cost_certainty": "要確認",
    },
    "snapshots": {
        "name": "EBS スナップショット (孤立)",
        "rule_id": "snapshots.orphan",
        "cost_certainty": "要確認",
    },
    "logs": {
        "name": "CloudWatch Logs (無期限保持)",
        "rule_id": "logs.never_expire",
        "cost_certainty": "要確認",
    },
    "nat": {
        "name": "NAT Gateway (通信ゼロ)",
        "rule_id": "nat.idle",
        "cost_certainty": "要確認",
    },
}

_EBS_RATES_USD_PER_GB: dict[str, float] = {
    "gp3": 0.08,
    "gp2": 0.10,
    "io1": 0.125,
    "io2": 0.125,
    "st1": 0.045,
    "sc1": 0.015,
    "standard": 0.05,
}

_ACCESS_DENIED_CODES: frozenset[str] = frozenset(
    {
        "AccessDenied",
        "AccessDeniedException",
        "UnauthorizedOperation",
        "UnauthorizedAccess",
        "UnauthorizedClientException",
        "Forbidden",
        "AuthorizationError",
        "AuthFailure",
        "InsufficientPermissions",
        "InsufficientPrivilegesException",
        "NotAuthorized",
        "NotAuthorizedException",
        "OperationNotPermitted",
        "InvalidPermission",
    }
)

_UNSUPPORTED_REGION_CODES: frozenset[str] = frozenset(
    {
        "UnrecognizedClientException",
        "InvalidAction",
        "OptInRequired",
        "UnsupportedOperation",
        "UnsupportedOperationException",
        "InvalidOperationException",
        "RegionDisabled",
        "InvalidRegion",
        "NotAvailableInRegion",
        "UnsupportedRegion",
        "UnknownOperationException",
        "InvalidEndpointException",
    }
)

_ISO_DT_PATTERN = re.compile(r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})")

PRO_BOOTH_URL: str = "https://crzhck.booth.pm/items/9293573"
PRO_ZENN_URL: str = "https://zenn.dev/cerezohack/articles/892c78e4898a7d"


# ==============================================================================
# データクラス定義
# ==============================================================================


@dataclass
class QuickCheckConfig:
    """クイック診断の実行設定。"""

    selected_services: list[str] = field(default_factory=lambda: list(SUPPORTED_SERVICES))
    regions: list[str] = field(default_factory=list)
    idle_days: int = 14
    snapshot_age_days: int = 90
    fx_rate: float = 150.0
    demo: bool = False
    no_pro_notice: bool = False


@dataclass
class Finding:
    """検知された個別放置リソース情報。"""

    service_key: str
    service_name: str
    rule_id: str
    region: str
    resource_id: str
    resource_name: str
    severity: str
    monthly_cost_usd: float
    cost_certainty: str
    reason: str
    safety_check: str


@dataclass
class CheckRecord:
    """サービス×リージョン単位の検査実行結果。"""

    service_key: str
    region: str
    status: str
    findings_count: int = 0
    detail: str = ""


@dataclass
class QuickCheckReport:
    """監査全体の集計レポート。"""

    generated_at: str
    mode: str
    account_label: str
    scanned_regions: list[str]
    selected_services: list[str]
    fx_rate: float
    findings: list[Finding]
    check_records: list[CheckRecord]

    def to_dict(self) -> dict[str, Any]:
        """JSON 出力向けの辞書表現を構築して返す。"""
        total_usd = round(sum(float(f.monthly_cost_usd) for f in self.findings), 2)
        total_jpy = round(total_usd * float(self.fx_rate))
        severity_counts = {"High": 0, "Medium": 0, "Low": 0}
        for item in self.findings:
            if item.severity in severity_counts:
                severity_counts[item.severity] += 1

        status_counts = {
            CHECK_STATUS_CHECKED: 0,
            CHECK_STATUS_ACCESS_DENIED: 0,
            CHECK_STATUS_UNSUPPORTED_REGION: 0,
            CHECK_STATUS_ERROR: 0,
        }
        for rec in self.check_records:
            status_counts[rec.status] = status_counts.get(rec.status, 0) + 1

        return {
            "generated_at": self.generated_at,
            "mode": self.mode,
            "account_label": self.account_label,
            "scanned_regions": self.scanned_regions,
            "selected_services": self.selected_services,
            "fx_rate": self.fx_rate,
            "summary": {
                "findings_count": len(self.findings),
                "severity_counts": severity_counts,
                "total_monthly_cost_usd": total_usd,
                "total_monthly_cost_jpy": total_jpy,
                "check_status_counts": status_counts,
            },
            "findings": [asdict(f) for f in self.findings],
            "check_records": [asdict(r) for r in self.check_records],
        }


# ==============================================================================
# 共通ヘルパー関数
# ==============================================================================


def parse_csv_list(csv_value: Optional[str]) -> list[str]:
    """カンマ区切り文字列を重複排除済みリストへ変換する。"""
    if not csv_value:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for raw in str(csv_value).split(","):
        item = raw.strip()
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def resolve_services(services_csv: Optional[str] = None) -> list[str]:
    """--services 指定を正規化・重複排除・検証して対象サービスリストを返す。"""
    if not services_csv or not str(services_csv).strip():
        return list(SUPPORTED_SERVICES)

    parsed: list[str] = []
    seen: set[str] = set()
    for raw in parse_csv_list(services_csv):
        key = raw.lower()
        if key not in seen:
            seen.add(key)
            parsed.append(key)

    unknown = [s for s in parsed if s not in SUPPORTED_SERVICES]
    if unknown:
        supported_str = ", ".join(SUPPORTED_SERVICES)
        raise ValueError(
            f"未対応のサービスキーです: {', '.join(unknown)}（対応キー: {supported_str}）"
        )
    return parsed


def classify_boto_error(exc: Exception) -> str:
    """Boto3 / Botocore 例外を「権限不足」「リージョン非対応」「一般エラー」に分類する。"""
    exc_name = type(exc).__name__
    msg = str(exc)
    msg_lower = msg.lower()

    if exc_name in {"EndpointConnectionError", "UnknownEndpointError"}:
        return CHECK_STATUS_UNSUPPORTED_REGION
    if "could not connect to the endpoint url" in msg_lower or "invalid endpoint" in msg_lower:
        return CHECK_STATUS_UNSUPPORTED_REGION

    error_code = ""
    error_message = msg
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        err = response.get("Error") or {}
        if isinstance(err, dict):
            error_code = str(err.get("Code") or "").strip()
            if err.get("Message"):
                error_message = str(err.get("Message"))

    if not error_code:
        error_code = str(getattr(exc, "error_code", "") or "").strip()

    error_msg_lower = error_message.lower()

    if error_code in _ACCESS_DENIED_CODES or error_code.startswith(("AccessDenied", "Unauthorized")):
        return CHECK_STATUS_ACCESS_DENIED
    if "is not authorized to perform" in error_msg_lower or "access denied" in error_msg_lower:
        return CHECK_STATUS_ACCESS_DENIED

    if error_code in _UNSUPPORTED_REGION_CODES:
        return CHECK_STATUS_UNSUPPORTED_REGION
    if error_code in {"ValidationException", "InvalidParameterValue", "InvalidInputException"}:
        region_markers = (
            "not supported in this region",
            "unsupported region",
            "not available in region",
            "not available in the",
            "not enabled in this region",
            "region is not supported",
        )
        if any(marker in error_msg_lower for marker in region_markers):
            return CHECK_STATUS_UNSUPPORTED_REGION
    if "not subscribed to this service" in error_msg_lower or "opt-in" in error_msg_lower:
        return CHECK_STATUS_UNSUPPORTED_REGION

    return CHECK_STATUS_ERROR


def _now_utc() -> datetime:
    """現在時刻（UTC）を返す。"""
    return datetime.now(timezone.utc)


def _parse_datetime(value: Any) -> Optional[datetime]:
    """datetime または ISO 日時文字列を UTC aware datetime へ変換する。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    if isinstance(value, str):
        match = _ISO_DT_PATTERN.search(value.strip())
        if match:
            try:
                return datetime.fromisoformat(match.group(1).replace(" ", "T")).replace(tzinfo=timezone.utc)
            except ValueError:
                return None
    return None


def _days_since(value: Any, now: Optional[datetime] = None) -> Optional[float]:
    """基準日時からの経過日数を算出する。"""
    dt = _parse_datetime(value)
    if dt is None:
        return None
    ref = now or _now_utc()
    return max(0.0, (ref - dt).total_seconds() / 86400.0)


def _tag_name(tags: Any, fallback: str = "") -> str:
    """AWS タグ配列から Name タグを取得する。"""
    if isinstance(tags, dict):
        val = tags.get("Name")
        return str(val).strip() if val is not None else fallback
    if isinstance(tags, (list, tuple)):
        for item in tags:
            if isinstance(item, dict) and item.get("Key") == "Name":
                val = item.get("Value")
                if val is not None and str(val).strip():
                    return str(val).strip()
    return fallback


def _call_paginated(
    client: Any,
    method_name: str,
    result_key: str,
    token_param: str = "NextToken",
    **kwargs: Any,
) -> list[Any]:
    """NextToken / nextToken を辿ってページネーション結果を全件取得する。"""
    fn = getattr(client, method_name, None)
    if not callable(fn):
        return []

    items: list[Any] = []
    next_token: Optional[str] = None
    seen_tokens: set[str] = set()

    while True:
        call_kwargs = dict(kwargs)
        if next_token:
            call_kwargs[token_param] = next_token
        resp = fn(**call_kwargs)
        if not isinstance(resp, dict):
            break

        chunk = resp.get(result_key)
        if isinstance(chunk, list):
            items.extend(chunk)

        token_val = resp.get("NextToken") or resp.get("nextToken") or resp.get("Marker")
        if isinstance(token_val, str) and token_val and token_val not in seen_tokens:
            seen_tokens.add(token_val)
            next_token = token_val
        else:
            break

    return items


def _get_metric_sum(
    cw_client: Any,
    namespace: str,
    metric_name: str,
    dimensions: list[dict[str, str]],
    days: int,
) -> float:
    """CloudWatch メトリクスの指定日数分の合計値を取得する（最小権限 GetMetricData 優先）。"""
    if cw_client is None or days <= 0:
        return 0.0

    end_time = _now_utc()
    start_time = end_time - timedelta(days=days)
    period = 86400
    values: list[float] = []
    used_get_metric_data = False

    get_data_fn = getattr(cw_client, "get_metric_data", None)
    if callable(get_data_fn):
        next_token: Optional[str] = None
        seen_tokens: set[str] = set()
        while True:
            kwargs: dict[str, Any] = {
                "MetricDataQueries": [
                    {
                        "Id": "m1",
                        "MetricStat": {
                            "Metric": {
                                "Namespace": namespace,
                                "MetricName": metric_name,
                                "Dimensions": dimensions,
                            },
                            "Period": period,
                            "Stat": "Sum",
                        },
                        "ReturnData": True,
                    }
                ],
                "StartTime": start_time,
                "EndTime": end_time,
            }
            if next_token:
                kwargs["NextToken"] = next_token
            resp = get_data_fn(**kwargs)
            if isinstance(resp, dict) and "MetricDataResults" in resp:
                used_get_metric_data = True
                for res in resp.get("MetricDataResults") or []:
                    for val in res.get("Values") or []:
                        if val is not None:
                            values.append(float(val))
                token_val = resp.get("NextToken")
                if isinstance(token_val, str) and token_val and token_val not in seen_tokens:
                    seen_tokens.add(token_val)
                    next_token = token_val
                else:
                    break
            else:
                break

    if not used_get_metric_data:
        get_stats_fn = getattr(cw_client, "get_metric_statistics", None)
        if callable(get_stats_fn):
            resp_stats = get_stats_fn(
                Namespace=namespace,
                MetricName=metric_name,
                Dimensions=dimensions,
                StartTime=start_time,
                EndTime=end_time,
                Period=period,
                Statistics=["Sum"],
            )
            if isinstance(resp_stats, dict):
                for dp in resp_stats.get("Datapoints") or []:
                    if isinstance(dp, dict) and dp.get("Sum") is not None:
                        values.append(float(dp["Sum"]))

    return float(sum(values)) if values else 0.0


def _make_finding(
    service_key: str,
    region: str,
    resource_id: str,
    resource_name: str,
    severity: str,
    monthly_cost_usd: float,
    reason: str,
    safety_check: str,
) -> Finding:
    """SERVICE_META を補完して Finding を生成する。"""
    meta = SERVICE_META[service_key]
    return Finding(
        service_key=service_key,
        service_name=meta["name"],
        rule_id=meta["rule_id"],
        region=region,
        resource_id=resource_id,
        resource_name=resource_name or resource_id,
        severity=severity,
        monthly_cost_usd=round(float(monthly_cost_usd), 2),
        cost_certainty=meta["cost_certainty"],
        reason=reason,
        safety_check=safety_check,
    )


# ==============================================================================
# 定番 5 サービス監査ロジック（100% ReadOnly）
# ==============================================================================


def check_eip(session: Any, region: str, config: QuickCheckConfig) -> list[Finding]:
    """未紐付けの Elastic IP（eip.unassociated）のみを検知する。"""
    ec2 = session.client("ec2", region_name=region)
    addresses = _call_paginated(ec2, "describe_addresses", "Addresses")
    findings: list[Finding] = []

    for addr in addresses:
        if not isinstance(addr, dict):
            continue
        is_associated = bool(
            addr.get("AssociationId") or addr.get("InstanceId") or addr.get("NetworkInterfaceId")
        )
        if is_associated:
            continue

        alloc_id = str(addr.get("AllocationId") or addr.get("PublicIp") or "")
        pub_ip = str(addr.get("PublicIp") or "")
        if not alloc_id:
            continue
        name = _tag_name(addr.get("Tags"), pub_ip or alloc_id)

        findings.append(
            _make_finding(
                service_key="eip",
                region=region,
                resource_id=alloc_id,
                resource_name=name,
                severity="Medium",
                monthly_cost_usd=3.60,
                reason=f"Elastic IP ({pub_ip or alloc_id}) がどの EC2/ENI にも紐付かず放置されています。",
                safety_check=(
                    f"DNS レコードや外部ファイアウォール許可リストに {pub_ip or alloc_id} が"
                    "登録されていないか確認してから解放してください。"
                ),
            )
        )
    return findings


def _estimate_ebs_cost_usd(vol_type: str, size_gb: int) -> float:
    """EBS ボリューム種別と容量から月額概算 USD を算出する。"""
    rate = _EBS_RATES_USD_PER_GB.get(vol_type.lower(), 0.10)
    return round(max(0.50, float(size_gb) * rate), 2)


def check_ebs(session: Any, region: str, config: QuickCheckConfig) -> list[Finding]:
    """未アタッチ（available）状態の EBS ボリューム（ebs.unattached）を検知する。"""
    ec2 = session.client("ec2", region_name=region)
    now = _now_utc()
    volumes = _call_paginated(
        ec2,
        "describe_volumes",
        "Volumes",
        Filters=[{"Name": "status", "Values": ["available"]}],
    )
    findings: list[Finding] = []

    for vol in volumes:
        if not isinstance(vol, dict):
            continue
        if vol.get("State") not in (None, "available"):
            continue
        if vol.get("Attachments"):
            continue

        vol_id = str(vol.get("VolumeId") or "")
        if not vol_id:
            continue
        size_gb = int(vol.get("Size") or 0)
        vol_type = str(vol.get("VolumeType") or "gp3")
        est_cost = _estimate_ebs_cost_usd(vol_type, size_gb)
        age_days = _days_since(vol.get("CreateTime"), now=now)
        age_text = f"（作成から約 {int(age_days)} 日経過）" if age_days is not None else ""
        severity = "High" if est_cost >= 10.0 or size_gb >= 100 else "Medium"
        name = _tag_name(vol.get("Tags"), vol_id)

        findings.append(
            _make_finding(
                service_key="ebs",
                region=region,
                resource_id=vol_id,
                resource_name=name,
                severity=severity,
                monthly_cost_usd=est_cost,
                reason=f"EBS ボリューム ({vol_type}, {size_gb} GB) が未アタッチ状態です{age_text}。",
                safety_check=(
                    f"aws ec2 create-snapshot --region {region} --volume-id {vol_id} で事前バックアップ後、"
                    "停止中 EC2 からの一時切り離しでないか確認してください。"
                ),
            )
        )
    return findings


def check_snapshots(session: Any, region: str, config: QuickCheckConfig) -> list[Finding]:
    """元ボリューム不在・AMI 未参照・長期保持の孤立スナップショット（snapshots.orphan）を検知する。"""
    ec2 = session.client("ec2", region_name=region)
    now = _now_utc()

    snapshots = _call_paginated(ec2, "describe_snapshots", "Snapshots", OwnerIds=["self"])
    volumes = _call_paginated(ec2, "describe_volumes", "Volumes")
    images = _call_paginated(ec2, "describe_images", "Images", Owners=["self"])

    existing_volumes = {
        str(v["VolumeId"]) for v in volumes if isinstance(v, dict) and v.get("VolumeId")
    }

    ami_snapshot_ids: set[str] = set()
    for img in images:
        if not isinstance(img, dict):
            continue
        for bdm in img.get("BlockDeviceMappings") or []:
            if isinstance(bdm, dict):
                ebs_info = bdm.get("Ebs") or {}
                if isinstance(ebs_info, dict) and ebs_info.get("SnapshotId"):
                    ami_snapshot_ids.add(str(ebs_info["SnapshotId"]))

    findings: list[Finding] = []
    for snap in snapshots:
        if not isinstance(snap, dict):
            continue
        snap_id = str(snap.get("SnapshotId") or "")
        if not snap_id:
            continue

        age_days = _days_since(snap.get("StartTime"), now=now)
        if age_days is None or age_days <= config.snapshot_age_days:
            continue

        vol_id = str(snap.get("VolumeId") or "")
        if vol_id in existing_volumes or snap_id in ami_snapshot_ids:
            continue

        vol_size = int(snap.get("VolumeSize") or 0)
        est_cost = round(max(0.50, vol_size * 0.05), 2)
        name = _tag_name(snap.get("Tags"), snap_id)

        findings.append(
            _make_finding(
                service_key="snapshots",
                region=region,
                resource_id=snap_id,
                resource_name=name,
                severity="Medium",
                monthly_cost_usd=est_cost,
                reason=(
                    f"元ボリューム ({vol_id or '不明'}) 不在かつ AMI 未参照の孤立スナップショットです"
                    f"（{int(age_days)} 日経過 > 閾値 {config.snapshot_age_days} 日）。"
                ),
                safety_check=(
                    f"aws ec2 describe-snapshots --region {region} --snapshot-ids {snap_id} "
                    "および AWS Backup 管理対象でないか確認してください。"
                ),
            )
        )
    return findings


def check_logs(session: Any, region: str, config: QuickCheckConfig) -> list[Finding]:
    """保持期間が Never expire（無期限）の CloudWatch Logs グループを検知する。"""
    logs_client = session.client("logs", region_name=region)
    log_groups = _call_paginated(logs_client, "describe_log_groups", "logGroups", token_param="nextToken")
    findings: list[Finding] = []

    for lg in log_groups:
        if not isinstance(lg, dict):
            continue
        if lg.get("retentionInDays") is not None:
            continue
        lg_name = str(lg.get("logGroupName") or "")
        if not lg_name:
            continue

        stored_bytes = int(lg.get("storedBytes") or 0)
        size_gb = stored_bytes / (1024**3)
        est_cost = round(max(0.50, size_gb * 0.03), 2) if stored_bytes > 0 else 0.0
        severity = "Medium" if size_gb >= 10.0 else "Low"

        findings.append(
            _make_finding(
                service_key="logs",
                region=region,
                resource_id=lg_name,
                resource_name=lg_name,
                severity=severity,
                monthly_cost_usd=est_cost,
                reason=f"保持期間が「Never expire（無期限）」のままです（保存容量: {size_gb:.3f} GB）。",
                safety_check="監査要件を確認し、長期保存が必要なログは S3 保管後に保持日数を設定してください。",
            )
        )
    return findings


def check_nat(session: Any, region: str, config: QuickCheckConfig) -> list[Finding]:
    """一定期間トラフィックがゼロの放置 NAT Gateway（nat.idle）を検知する。"""
    ec2 = session.client("ec2", region_name=region)
    cw = session.client("cloudwatch", region_name=region)
    nat_gateways = _call_paginated(ec2, "describe_nat_gateways", "NatGateways")
    findings: list[Finding] = []

    monthly_est = 44.64 if region == "ap-northeast-1" else 32.40
    for ngw in nat_gateways:
        if not isinstance(ngw, dict) or ngw.get("State") != "available":
            continue
        nat_id = str(ngw.get("NatGatewayId") or "")
        if not nat_id:
            continue

        dims = [{"Name": "NatGatewayId", "Value": nat_id}]
        bytes_out = _get_metric_sum(cw, "AWS/NATGateway", "BytesOutToDestination", dims, config.idle_days)
        bytes_in = _get_metric_sum(cw, "AWS/NATGateway", "BytesInFromSource", dims, config.idle_days)
        if bytes_out == 0.0 and bytes_in == 0.0:
            name = _tag_name(ngw.get("Tags"), nat_id)
            findings.append(
                _make_finding(
                    service_key="nat",
                    region=region,
                    resource_id=nat_id,
                    resource_name=name,
                    severity="High",
                    monthly_cost_usd=monthly_est,
                    reason=f"直近 {config.idle_days} 日間の送受信トラフィックが 0 バイトです。",
                    safety_check=(
                        f"aws ec2 describe-route-tables --region {region} "
                        f"--filters Name=route.nat-gateway-id,Values={nat_id} で参照ルート有無を確認してください。"
                    ),
                )
            )
    return findings


_CHECK_HANDLERS: dict[str, Callable[[Any, str, QuickCheckConfig], list[Finding]]] = {
    "eip": check_eip,
    "ebs": check_ebs,
    "snapshots": check_snapshots,
    "logs": check_logs,
    "nat": check_nat,
}


# ==============================================================================
# デモデータ＆監査オーケストレーション
# ==============================================================================


def build_demo_report(config: QuickCheckConfig) -> QuickCheckReport:
    """実 AWS へ接続せずに定番 5 サービスのサンプル診断レポートを生成する。"""
    demo_findings: list[Finding] = [
        _make_finding(
            service_key="nat",
            region="ap-northeast-1",
            resource_id="nat-0demo1a2b3c4d5e6f",
            resource_name="dev-poc-nat-gw",
            severity="High",
            monthly_cost_usd=44.64,
            reason=f"直近 {config.idle_days} 日間の送受信トラフィックが 0 バイトです。",
            safety_check="aws ec2 describe-route-tables --region ap-northeast-1 --filters Name=route.nat-gateway-id,Values=nat-0demo1a2b3c4d5e6f を確認してください。",
        ),
        _make_finding(
            service_key="ebs",
            region="ap-northeast-1",
            resource_id="vol-0demo9f8e7d6c5b4a",
            resource_name="old-migration-data",
            severity="High",
            monthly_cost_usd=12.00,
            reason="EBS ボリューム (gp3, 150 GB) が未アタッチ状態です（作成から約 64 日経過）。",
            safety_check="aws ec2 create-snapshot --region ap-northeast-1 --volume-id vol-0demo9f8e7d6c5b4a で事前バックアップしてください。",
        ),
        _make_finding(
            service_key="ebs",
            region="ap-northeast-3",
            resource_id="vol-0demo2a3b4c5d6e7f",
            resource_name="osaka-temp-disk",
            severity="Medium",
            monthly_cost_usd=2.00,
            reason="EBS ボリューム (gp2, 20 GB) が未アタッチ状態です（作成から約 41 日経過）。",
            safety_check="aws ec2 create-snapshot --region ap-northeast-3 --volume-id vol-0demo2a3b4c5d6e7f で事前バックアップしてください。",
        ),
        _make_finding(
            service_key="snapshots",
            region="ap-northeast-1",
            resource_id="snap-0demo778899aabbcc",
            resource_name="legacy-batch-backup",
            severity="Medium",
            monthly_cost_usd=5.00,
            reason=f"元ボリューム (vol-0removed0001) 不在かつ AMI 未参照の孤立スナップショットです（145 日経過 > 閾値 {config.snapshot_age_days} 日）。",
            safety_check="aws ec2 describe-snapshots --region ap-northeast-1 --snapshot-ids snap-0demo778899aabbcc を確認してください。",
        ),
        _make_finding(
            service_key="eip",
            region="ap-northeast-1",
            resource_id="eipalloc-0demo11223344",
            resource_name="198.51.100.25",
            severity="Medium",
            monthly_cost_usd=3.60,
            reason="Elastic IP (198.51.100.25) がどの EC2/ENI にも紐付かず放置されています。",
            safety_check="DNS レコードや外部ファイアウォール許可リストに 198.51.100.25 が登録されていないか確認してください。",
        ),
        _make_finding(
            service_key="logs",
            region="us-east-1",
            resource_id="/aws/lambda/poc-test-worker",
            resource_name="/aws/lambda/poc-test-worker",
            severity="Low",
            monthly_cost_usd=0.50,
            reason="保持期間が「Never expire（無期限）」のままです（保存容量: 4.200 GB）。",
            safety_check="監査要件を確認し、長期保存が必要なログは S3 保管後に保持日数を設定してください。",
        ),
    ]

    selected_set = set(config.selected_services)
    scanned_regions = list(config.regions) if config.regions else ["ap-northeast-1", "ap-northeast-3", "us-east-1"]
    region_set = set(scanned_regions)
    filtered = [f for f in demo_findings if f.service_key in selected_set and f.region in region_set]

    records: list[CheckRecord] = []
    for region in scanned_regions:
        for svc_key in config.selected_services:
            cnt = sum(1 for f in filtered if f.region == region and f.service_key == svc_key)
            records.append(
                CheckRecord(
                    service_key=svc_key,
                    region=region,
                    status=CHECK_STATUS_CHECKED,
                    findings_count=cnt,
                    detail=f"{SERVICE_META[svc_key]['name']}: {cnt} 件検出",
                )
            )

    return QuickCheckReport(
        generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        mode="demo",
        account_label="demo-account",
        scanned_regions=scanned_regions,
        selected_services=list(config.selected_services),
        fx_rate=config.fx_rate,
        findings=filtered,
        check_records=records,
    )


def discover_enabled_regions(session: Any) -> list[str]:
    """アカウント内で有効化されているリージョン一覧を取得する。"""
    if session is None:
        return ["ap-northeast-1"]

    default_region = getattr(session, "region_name", None) or "ap-northeast-1"
    try:
        ec2 = session.client("ec2", region_name=default_region)
        resp = ec2.describe_regions(
            AllRegions=False,
            Filters=[{"Name": "opt-in-status", "Values": ["opt-in-not-required", "opted-in"]}],
        )
        regions = [
            str(r["RegionName"])
            for r in (resp.get("Regions") or [])
            if isinstance(r, dict) and r.get("RegionName")
        ]
        if regions:
            return sorted(set(regions))
    except Exception:
        pass
    return [default_region]


def _create_boto3_session() -> Any:
    """Boto3 セッションを遅延インポートで生成する。"""
    import boto3

    return boto3.Session()


def run_quick_check(config: QuickCheckConfig, session: Optional[Any] = None) -> QuickCheckReport:
    """設定に基づきデモ診断または実 AWS ReadOnly 診断を実行する。"""
    if config.demo:
        return build_demo_report(config)

    if session is None:
        session = _create_boto3_session()

    scanned_regions = list(config.regions) if config.regions else discover_enabled_regions(session)
    findings: list[Finding] = []
    check_records: list[CheckRecord] = []

    for region in scanned_regions:
        for svc_key in config.selected_services:
            handler = _CHECK_HANDLERS[svc_key]
            svc_name = SERVICE_META[svc_key]["name"]
            try:
                svc_findings = handler(session, region, config)
                findings.extend(svc_findings)
                check_records.append(
                    CheckRecord(
                        service_key=svc_key,
                        region=region,
                        status=CHECK_STATUS_CHECKED,
                        findings_count=len(svc_findings),
                        detail=f"{svc_name}: {len(svc_findings)} 件検出" if svc_findings else f"{svc_name}: 放置リソースなし",
                    )
                )
            except Exception as exc:
                status = classify_boto_error(exc)
                check_records.append(
                    CheckRecord(
                        service_key=svc_key,
                        region=region,
                        status=status,
                        findings_count=0,
                        detail=f"{svc_name}: {status} ({type(exc).__name__})",
                    )
                )

    return QuickCheckReport(
        generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        mode="live",
        account_label="aws-current-account",
        scanned_regions=scanned_regions,
        selected_services=list(config.selected_services),
        fx_rate=config.fx_rate,
        findings=findings,
        check_records=check_records,
    )


# ==============================================================================
# レポート整形・CLI エントリポイント
# ==============================================================================


def format_console_report(report: QuickCheckReport) -> str:
    """コンソール表示用の整形テキストを生成する。"""
    summary = report.to_dict()["summary"]
    sev = summary["severity_counts"]
    st = summary["check_status_counts"]

    lines: list[str] = [
        "=" * 78,
        "AWS 放置課金・定番 5 サービス クイック診断レポート（100% ReadOnly / Free Lite）",
        "=" * 78,
        f"実行モード        : {report.mode} | 実行時刻(UTC): {report.generated_at}",
        f"対象リージョン    : {', '.join(report.scanned_regions)} ({len(report.scanned_regions)} リージョン)",
        f"対象サービス      : {', '.join(report.selected_services)}",
        f"検出件数          : {summary['findings_count']} 件 (High: {sev['High']} / Medium: {sev['Medium']} / Low: {sev['Low']})",
        f"月額削減目安      : USD {summary['total_monthly_cost_usd']:,.2f} / 月 (約 {summary['total_monthly_cost_jpy']:,} 円 @ {report.fx_rate:g} 円)",
        (
            "検査ステータス    : "
            f"checked={st['checked']}, "
            f"skipped_access_denied={st['skipped_access_denied']}, "
            f"skipped_unsupported_region={st['skipped_unsupported_region']}, "
            f"error={st['error']}"
        ),
        "-" * 78,
    ]

    if not report.findings:
        lines.append("放置課金の候補リソースは検出されませんでした。")
    else:
        severity_order = {"High": 0, "Medium": 1, "Low": 2}
        sorted_findings = sorted(
            report.findings,
            key=lambda f: (severity_order.get(f.severity, 9), -f.monthly_cost_usd, f.region, f.service_key),
        )
        lines.append(
            f"{'重要度':<6} | {'リージョン':<15} | {'サービス':<9} | {'ルールID':<17} | {'月額USD':>8} | リソースID / 理由"
        )
        lines.append("-" * 78)
        for item in sorted_findings:
            lines.append(
                f"{item.severity:<6} | {item.region:<15} | {item.service_key:<9} | "
                f"{item.rule_id:<17} | {item.monthly_cost_usd:>8.2f} | {item.resource_id}"
            )
            lines.append(f"       理由: {item.reason}")
            lines.append(f"       確認: {item.safety_check}")

    lines.append("-" * 78)
    lines.append("※ 本ツールは 100% ReadOnly です。削除前に必ずバックアップおよび依存関係をご確認ください。")

    return "\n".join(lines)


def append_pro_notice_if_enabled(text: str, no_pro_notice: bool) -> str:
    """--no-pro-notice 未指定時に Pro 完全版案内を末尾へ付加する。"""
    if no_pro_notice:
        return text
    notice = "\n".join(
        [
            "",
            "[より包括的な全社棚卸し・週次自動監視が必要な場合（Pro 完全版のご案内）]",
            "- 全 41 サービス対応（移行残存 DMS/Transfer・RDS 延長サポート・Private CA・使用中 IPv4 全棚卸し等）",
            "- 1 ファイル完結 HTML ダッシュボード・Excel 4 作業列 CSV・Terraform 週次監視基盤・安全削除 Runbook 同梱",
            f"- BOOTH 完全版: {PRO_BOOTH_URL} | 設計解説 (Zenn): {PRO_ZENN_URL}",
        ]
    )
    return text + notice


def build_arg_parser() -> argparse.ArgumentParser:
    """CLI 引数パーサーを構築する。"""
    parser = argparse.ArgumentParser(
        prog="aws_zombie_quick_check.py",
        description="AWS 放置課金・定番 5 サービス クイック診断ツール（100% ReadOnly / Free Lite）",
    )
    parser.add_argument(
        "--services",
        default=None,
        help="検査対象サービスキー（カンマ区切り、既定: eip,ebs,snapshots,logs,nat）",
    )
    parser.add_argument(
        "--regions",
        default=None,
        help="対象 AWS リージョン（カンマ区切り、未指定時はアカウント内の有効全リージョン）",
    )
    parser.add_argument(
        "--idle-days",
        type=int,
        default=14,
        help="NAT Gateway 通信ゼロ判定の日数閾値（既定: 14）",
    )
    parser.add_argument(
        "--snapshot-age-days",
        type=int,
        default=90,
        help="孤立スナップショット経過日数の閾値（既定: 90）",
    )
    parser.add_argument(
        "--fx-rate",
        type=float,
        default=150.0,
        help="USD から日本円への換算レート（既定: 150.0）",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="実 AWS へ接続せず 5 サービスを含むサンプル診断結果を出力する",
    )
    parser.add_argument(
        "--json-out",
        default=None,
        help="構造化 JSON レポートを書き出す出力ファイルパス（任意）",
    )
    parser.add_argument(
        "--no-pro-notice",
        action="store_true",
        help="出力末尾の Pro 完全版案内を非表示にする",
    )
    return parser


def config_from_args(args: argparse.Namespace) -> QuickCheckConfig:
    """解析済み引数から QuickCheckConfig を生成・検証する。"""
    if args.idle_days < 1:
        raise ValueError("--idle-days は 1 以上の整数を指定してください。")
    if args.snapshot_age_days < 0:
        raise ValueError("--snapshot-age-days は 0 以上の整数を指定してください。")
    if args.fx_rate <= 0:
        raise ValueError("--fx-rate は 0 より大きい数値を指定してください。")

    return QuickCheckConfig(
        selected_services=resolve_services(args.services),
        regions=parse_csv_list(args.regions),
        idle_days=int(args.idle_days),
        snapshot_age_days=int(args.snapshot_age_days),
        fx_rate=float(args.fx_rate),
        demo=bool(args.demo),
        no_pro_notice=bool(args.no_pro_notice),
    )


def main(argv: Optional[list[str]] = None) -> int:
    """CLI エントリポイント。"""
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        config = config_from_args(args)
    except ValueError as exc:
        print(f"引数エラー: {exc}", file=sys.stderr)
        return 2

    report = run_quick_check(config)
    output_text = append_pro_notice_if_enabled(
        format_console_report(report),
        no_pro_notice=config.no_pro_notice,
    )
    print(output_text)

    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"\nJSON レポートを出力しました: {out_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
