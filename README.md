# aws-zombie-quick-check（AWS 放置課金・定番 5 サービス クイック診断ツール）

![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-blue)
![Boto3 Only](https://img.shields.io/badge/Dependencies-Boto3%20only-green)
![100% ReadOnly](https://img.shields.io/badge/Permission-100%25%20ReadOnly-brightgreen)
![License: MIT](https://img.shields.io/badge/License-MIT-lightgrey)

**AWS CloudShell や手元のターミナルから 30 秒で「消し忘れの定番 5 サービス」を全リージョン一括棚卸しできる、100% ReadOnly の軽量 Python CLI ツール（Free Lite 版 / MIT License）です。**

- 追加ライブラリインストール不要（Python 3.9+ と `boto3` のみで動作）
- 削除・変更・停止 API は一切実装なし（最小権限 8 アクションの ReadOnly ポリシーを同梱）
- `--demo` モード搭載で、実 AWS 環境へ接続する前でも即座に出力を確認可能

---

## 1. AWS CloudShell 30 秒クイックスタート

AWS マネジメントコンソール右上の **CloudShell** を開き、以下を実行するだけで診断できます（AWS 環境への変更は一切行いません）。

```bash
# 1. リポジトリを取得（または aws_zombie_quick_check.py 単体を配置）
git clone https://github.com/toshi19731229/aws-zombie-quick-check.git
cd aws-zombie-quick-check

# 2. 実 AWS へ繋ぐ前にデモモードで出力イメージを確認
python3 aws_zombie_quick_check.py --demo

# 3. 東京リージョン（ap-northeast-1）のみを ReadOnly 診断
python3 aws_zombie_quick_check.py --regions ap-northeast-1

# 4. アカウント内の有効化済み全リージョンを一括診断 ＋ JSON 保存
python3 aws_zombie_quick_check.py --fx-rate 150 --json-out quick_check_report.json
```

### 主な CLI オプション

| オプション | 既定値 | 説明 |
| :--- | :--- | :--- |
| `--services` | `eip,ebs,snapshots,logs,nat` | 診断対象サービスをカンマ区切りで指定 |
| `--regions` | 全有効リージョン自動取得 | 対象 AWS リージョンをカンマ区切りで指定（例：`ap-northeast-1,us-east-1`） |
| `--idle-days` | `14` | NAT Gateway 通信ゼロ判定の日数閾値 |
| `--snapshot-age-days` | `90` | 孤立スナップショット判定の経過日数閾値 |
| `--fx-rate` | `150.0` | USD から日本円への換算レート |
| `--demo` | 無効 | 実 AWS に接続せずサンプル診断結果を出力 |
| `--json-out` | なし | 構造化 JSON レポートの出力パス |
| `--no-pro-notice` | 無効 | 出力末尾の Pro 完全版案内を非表示化 |

---

## 2. 対応 5 サービスと検知基準・月額目安

| キー | 対象リソース | ルール ID | 主な検知条件 | 月額目安（概算基準） | 確認区分 |
| :--- | :--- | :--- | :--- | :--- | :---: |
| `eip` | Elastic IP（未紐付け） | `eip.unassociated` | `AssociationId` / `InstanceId` / `NetworkInterfaceId` がすべて未設定 | USD 3.60 / 月（USD 0.005/時間・720h） | 確定値 |
| `ebs` | EBS ボリューム（未アタッチ） | `ebs.unattached` | `status=available` かつ `Attachments` が空 | 種別別単価×GB（最低 USD 0.50 / 月） | 要確認 |
| `snapshots` | EBS スナップショット（孤立） | `snapshots.orphan` | 元ボリューム不在・AMI 未参照かつ作成から `--snapshot-age-days` 日超 | 約 USD 0.05 / GB-月（最低 USD 0.50 / 月） | 要確認 |
| `logs` | CloudWatch Logs（無期限） | `logs.never_expire` | 保持期間 `retentionInDays` が未設定（Never expire） | 約 USD 0.03 / GB-月（0 GB は USD 0.00） | 要確認 |
| `nat` | NAT Gateway（通信ゼロ） | `nat.idle` | `available` かつ直近 `--idle-days` 日の送受信バイト合計が 0 | 東京約 USD 44.64 / 他 USD 32.40 / 月 | 要確認 |

> ※ 一部のサービスで IAM 権限不足（`skipped_access_denied`）やリージョン非対応（`skipped_unsupported_region`）が発生しても処理全体を停止せず、ステータス別件数を集計してグレースフルに継続します。

---

## 3. 実行出力サンプル（`--demo`）

```text
==============================================================================
AWS 放置課金・定番 5 サービス クイック診断レポート（100% ReadOnly / Free Lite）
==============================================================================
実行モード        : demo | 実行時刻(UTC): 2026-12-18T02:20:35Z
対象リージョン    : ap-northeast-1, ap-northeast-3, us-east-1 (3 リージョン)
対象サービス      : eip, ebs, snapshots, logs, nat
検出件数          : 6 件 (High: 2 / Medium: 3 / Low: 1)
月額削減目安      : USD 67.74 / 月 (約 10,161 円 @ 150 円)
検査ステータス    : checked=15, skipped_access_denied=0, skipped_unsupported_region=0, error=0
------------------------------------------------------------------------------
重要度    | リージョン           | サービス      | ルールID             |    月額USD | リソースID / 理由
------------------------------------------------------------------------------
High   | ap-northeast-1  | nat       | nat.idle          |    44.64 | nat-0demo1a2b3c4d5e6f
       理由: 直近 14 日間の送受信トラフィックが 0 バイトです。
       確認: aws ec2 describe-route-tables --region ap-northeast-1 --filters Name=route.nat-gateway-id,Values=nat-0demo1a2b3c4d5e6f を確認してください。
High   | ap-northeast-1  | ebs       | ebs.unattached    |    12.00 | vol-0demo9f8e7d6c5b4a
       理由: EBS ボリューム (gp3, 150 GB) が未アタッチ状態です（作成から約 64 日経過）。
       確認: aws ec2 create-snapshot --region ap-northeast-1 --volume-id vol-0demo9f8e7d6c5b4a で事前バックアップしてください。
Medium | ap-northeast-1  | snapshots | snapshots.orphan  |     5.00 | snap-0demo778899aabbcc
       理由: 元ボリューム (vol-0removed0001) 不在かつ AMI 未参照の孤立スナップショットです（145 日経過 > 閾値 90 日）。
       確認: aws ec2 describe-snapshots --region ap-northeast-1 --snapshot-ids snap-0demo778899aabbcc を確認してください。
Medium | ap-northeast-1  | eip       | eip.unassociated  |     3.60 | eipalloc-0demo11223344
       理由: Elastic IP (198.51.100.25) がどの EC2/ENI にも紐付かず放置されています。
       確認: DNS レコードや外部ファイアウォール許可リストに 198.51.100.25 が登録されていないか確認してください。
Medium | ap-northeast-3  | ebs       | ebs.unattached    |     2.00 | vol-0demo2a3b4c5d6e7f
       理由: EBS ボリューム (gp2, 20 GB) が未アタッチ状態です（作成から約 41 日経過）。
       確認: aws ec2 create-snapshot --region ap-northeast-3 --volume-id vol-0demo2a3b4c5d6e7f で事前バックアップしてください。
Low    | us-east-1       | logs      | logs.never_expire |     0.50 | /aws/lambda/poc-test-worker
       理由: 保持期間が「Never expire（無期限）」のままです（保存容量: 4.200 GB）。
       確認: 監査要件を確認し、長期保存が必要なログは S3 保管後に保持日数を設定してください。
------------------------------------------------------------------------------
※ 本ツールは 100% ReadOnly です。削除前に必ずバックアップおよび依存関係をご確認ください。
```

---

## 4. 100% ReadOnly 最小権限 IAM ポリシー（8 アクションのみ）

本番・検証アカウントで専用 IAM ポリシーを付与して実行する場合は、同梱の [iam/readonly_5services_policy.json](iam/readonly_5services_policy.json) をご利用ください。必要な 8 つの読み取り専用アクションのみを許可しています。

- `ec2:DescribeRegions`
- `ec2:DescribeAddresses`
- `ec2:DescribeVolumes`
- `ec2:DescribeSnapshots`
- `ec2:DescribeImages`
- `ec2:DescribeNatGateways`
- `cloudwatch:GetMetricData`
- `logs:DescribeLogGroups`

---

## 5. Free Lite 版（本リポジトリ） vs Pro 完全版（BOOTH）

本リポジトリ（Free Lite 版）は「定番 5 サービスの即時チェック」に特化しています。**高額な移行残存・RDS 延長サポート・Private CA・週次自動監視 Terraform・提出用レポート・安全削除 Runbook** が必要な場合は、東京・大阪実機 E2E 検証済みの Pro 完全版をご利用ください。

| 機能・同梱物 | Free Lite 版（本リポジトリ / 無料 MIT） | Pro 完全版（BOOTH / 有料パッケージ） |
| :--- | :---: | :---: |
| **対象サービス数** | 定番 **5 サービス**（`eip`, `ebs`, `snapshots`, `logs`, `nat`） | 基本 20 ＋ 拡張 21 ＝ **最大 41 サービス**（10 プリセット・対話メニュー） |
| **高度な課金盲点検知** | 未紐付け EIP / 孤立スナップショットのみ | **使用中パブリック IPv4 全件**・**未使用 AMI 横断参照**・**RDS 延長サポート**・**ODCR / Dedicated Hosts**・**Private CA（Disabled 継続課金）**・DMS / Transfer Family / Client VPN 等 |
| **横断必須タグ監査** | なし | `--required-tags Owner,Env` による所有者不明リソース抽出 |
| **出力レポート形式** | コンソールテキスト表 ＋ 簡易 JSON | **1 ファイル完結ビジュアル HTML** ＋ **UTF-8 BOM 付き Excel 4 作業列 CSV** ＋ JSON |
| **週次自動監視基盤** | なし（手動 CLI 実行のみ） | **Terraform 4 モジュール**（EventBridge + Lambda + S3 `history/`/`latest/` + SNS メール / Slack 通知） |
| **動的最小権限 IAM** | 5 サービス固定 JSON（8 アクション） | `enabled_checks` 変数と連動し **選択サービス分だけ ReadOnly IAM を動的生成** |
| **安全削除 Runbook・設計書** | 簡易確認コマンドのみ | **全 41 サービス安全削除チェックリスト・切り戻し手順・統制承認フロー・パラメータ設計書** |

- **Pro 完全版（BOOTH 商品ページ）**: https://crzhck.booth.pm/items/9293573
- **体系解説バイブル（Zenn Books / ¥2,000・冒頭 2 章無料）**: https://zenn.dev/cerezohack/books/21a48da2556576
- **全体設計解説（Zenn 無料記事）**: https://zenn.dev/cerezohack/articles/892c78e4898a7d
- **解説記事シリーズ（Qiita）**:
  - 固定費 5 選一括検出: https://qiita.com/cerezohack/items/93e4e2b5dbe8d5d592ff
  - Logs / ECR / AMI / スナップショット棚卸し: https://qiita.com/cerezohack/items/0751989f3c97839dcaa4
  - 移行案件後の DMS / Transfer / Client VPN 残存: https://qiita.com/cerezohack/items/424d9029bc8520933d4d
- **公式 X（最新情報）**: https://x.com/cloudinfrakit

---

## 6. テスト実行（開発者・検証用）

外部テストライブラリ不要で、Python 標準の `unittest` のみで動作します。

```bash
python3 -m py_compile aws_zombie_quick_check.py tests/test_quick_check.py
python3 -m unittest discover -s tests -v
```

---

## 7. 免責事項・ライセンス

- 表示される月額削減目安は代表単価およびメトリクスに基づく概算値であり、実際の AWS 請求額やリザーブドインスタンス・Savings Plans 等の割引条件によって異なります。
- リソースの削除・解放を行う際は、必ず事前のバックアップ取得および依存関係確認を実施してください。
- License: [MIT License](LICENSE)

---

## English Quick Summary

`aws-zombie-quick-check` is a lightweight, **100% ReadOnly** Python CLI (Python 3.9+ standard library + `boto3` only) to scan the top 5 forgotten AWS cost drivers across all enabled regions:

1. **Unassociated Elastic IPs** (`eip.unassociated`)
2. **Unattached EBS Volumes** (`ebs.unattached`)
3. **Orphan EBS Snapshots** (`snapshots.orphan`)
4. **CloudWatch Logs with Never Expire** (`logs.never_expire`)
5. **Idle NAT Gateways with 0 Traffic** (`nat.idle`)

```bash
python3 aws_zombie_quick_check.py --demo
python3 aws_zombie_quick_check.py --regions ap-northeast-1 --json-out report.json
```

See [iam/readonly_5services_policy.json](iam/readonly_5services_policy.json) for the minimal 8-action IAM policy.
