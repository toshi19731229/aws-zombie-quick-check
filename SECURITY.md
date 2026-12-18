# Security Policy

## 100% ReadOnly 設計の方針

`aws-zombie-quick-check` は **完全読み取り専用（100% ReadOnly）** で動作する診断ツールです。

- リソースを削除・停止・解放・変更する AWS API（`Delete*` / `Terminate*` / `Release*` / `Put*` / `Modify*` 等）は一切実装していません。
- 同梱の最小権限ポリシー（`iam/readonly_5services_policy.json`）も、`Describe*` / `GetMetricData` の **8 つの読み取り専用アクションのみ** に限定しています。
- 実行結果 JSON・コンソール出力には AWS アカウント ID を自動で含めない設計としています（ただしリソース ID やロググループ名等の自環境識別子を含むため、外部共有前には出力内容をご確認ください）。

## 脆弱性・不具合の報告方法

本リポジトリのコードや最小権限 IAM ポリシーにセキュリティ上の懸念や不具合を見つけた場合は、GitHub Issues または GitHub Security Advisories よりご報告ください。報告の際は、実環境の機密情報（AWS アカウント ID、アクセスキー、実運用 IP アドレス等）を含めないようお願いいたします。
