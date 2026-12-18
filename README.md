# NT548 Lab 3 — Giám sát microservices trên Kubernetes

Gateway gọi hai dịch vụ `catalog` và `orders` qua Kubernetes Service. Cả ba công bố `/metrics` để Prometheus thu thập số request theo mã HTTP và độ trễ. Grafana hiển thị số liệu của Kubernetes và ứng dụng. Alertmanager định tuyến cảnh báo Lab 3 tới Slack và email.

## 1. Tạo cluster local và triển khai ứng dụng

Chạy các lệnh bằng Bash trên Linux hoặc trong một máy ảo Linux có Docker, `kind` (v0.30 trở lên), `kubectl` 1.34 và Helm 3. Cấu hình dùng Kubernetes `v1.34.0`, Cilium `1.19.1`, cert-manager `v1.19.4` và kube-prometheus-stack `91.9.0`. Dành tối thiểu 4 CPU và 6 GB RAM cho môi trường chạy Docker.

```bash
export KUBECONFIG="${TMPDIR:-/tmp}/nt548-lab3.kubeconfig"
kind create cluster --name nt548-lab3 --config cluster/kind.yaml --kubeconfig "$KUBECONFIG" --wait 0s
```

Kind tạo context `kind-nt548-lab3`. Dùng cùng biến `KUBECONFIG` đã đặt ở trên trong từng terminal chạy lệnh Kubernetes của bài lab.

```bash
helm upgrade --install cilium cilium --repo https://helm.cilium.io/ \
  --version 1.19.1 --namespace kube-system -f cluster/cilium-values.yaml \
  --wait --timeout 8m
kubectl wait node --all --for=condition=Ready --timeout=180s

docker build -t nt548-lab3-app:1.0 app
kind load docker-image nt548-lab3-app:1.0 --name nt548-lab3
kubectl apply -f app/kubernetes.yaml
kubectl -n lab3 wait deployment --all --for=condition=Available --timeout=180s
```

## 2. Cài monitoring, HTTPS và dashboard

```bash
helm upgrade --install monitoring oci://ghcr.io/prometheus-community/charts/kube-prometheus-stack \
  --version 91.9.0 --namespace monitoring --create-namespace \
  -f monitoring/values.yaml --wait --timeout 10m

helm upgrade --install cert-manager oci://quay.io/jetstack/charts/cert-manager \
  --version v1.19.4 --namespace cert-manager --create-namespace \
  --set crds.enabled=true --wait --timeout 5m

kubectl apply -f monitoring/servicemonitor.yaml -f monitoring/rules.yaml
kubectl apply -k monitoring/dashboards
kubectl apply -f monitoring/https.yaml
kubectl -n cert-manager wait certificate/lab3-ca --for=condition=Ready --timeout=180s
kubectl -n monitoring wait certificate/monitoring-tls --for=condition=Ready --timeout=180s
```

ClusterIssuer `lab3-selfsigned` tạo chứng chỉ gốc. ClusterIssuer `lab3-ca` dùng chứng chỉ đó để ký TLS cho ba hostname. Ingress Cilium chuyển tiếp HTTPS qua cổng `8443` trên máy chạy kind. Nếu kind chạy trong VM, có thể chuyển tiếp cổng bằng `ssh -L 8443:127.0.0.1:8443 <user>@<vm-ip>` rồi chạy `curl` từ máy host.

```bash
kubectl -n cert-manager get secret lab3-ca -o jsonpath='{.data.tls\.crt}' \
  | base64 -d > /tmp/nt548-lab3-ca.crt

for endpoint in prometheus:/-/ready alertmanager:/-/ready grafana:/api/health; do
  host=${endpoint%%:*}
  path=${endpoint#*:}
  curl --fail --silent --show-error --cacert /tmp/nt548-lab3-ca.crt \
    --resolve "$host.lab.test:8443:127.0.0.1" \
    -o /dev/null -w "$host → %{http_code}\n" "https://$host.lab.test:8443$path"
done
```

Với `curl.exe` dùng Schannel trên Windows, thêm `--ssl-revoke-best-effort` nếu CA nội bộ của lab không cung cấp thông tin thu hồi. Giữ `--cacert` và `--resolve` trong lệnh kiểm tra.

Để mở bằng trình duyệt, trỏ `prometheus.lab.test`, `alertmanager.lab.test` và `grafana.lab.test` về `127.0.0.1` trên máy mở trình duyệt và dùng chứng chỉ CA vừa xuất để xác minh TLS. Mở `https://prometheus.lab.test:8443/targets` để kiểm tra ba target của `lab3-app` ở trạng thái `UP`. Đăng nhập Grafana bằng user `admin` và lấy mật khẩu sinh bởi Helm từ Secret trên máy của nhóm.

Nếu `lab3-app` vẫn chưa xuất hiện sau khi đã apply ServiceMonitor, kiểm tra cấu hình đang chạy ở trang **Status → Configuration**. Khi Operator đã sinh cấu hình mới nhưng Prometheus vẫn đang dùng cấu hình cũ, chạy `kubectl -n monitoring rollout restart statefulset/prometheus-monitoring-prometheus` rồi kiểm tra lại target sau khi Pod sẵn sàng.

```bash
kubectl -n monitoring get secret monitoring-grafana -o jsonpath='{.data.admin-password}' \
  | base64 -d; printf '\n'
```

Trong Grafana, mở **NT548 Lab 3 - Kubernetes**, lọc namespace `lab3` rồi kiểm tra CPU, RAM, số Pod và trạng thái Pod. Dashboard **NT548 Lab 3 - Microservices** hiển thị request rate, tỷ lệ lỗi 5xx, độ trễ P95 và replica sẵn sàng. Hai JSON được Grafana sidecar nạp từ ConfigMap `lab3-grafana-dashboards`.

## 3. Cấu hình Slack và email

Tạo Slack Incoming Webhook và tài khoản SMTP có quyền gửi mail. Với Gmail, dùng mật khẩu ứng dụng. Nhập thông tin nhạy cảm trực tiếp trong terminal và lưu vào Kubernetes Secret.

```bash
read -rsp 'Slack webhook URL: ' slack_webhook; printf '\n'
read -rsp 'SMTP app password: ' smtp_password; printf '\n'
kubectl -n monitoring create secret generic lab3-notification-credentials \
  --from-file=slack-webhook=<(printf '%s' "$slack_webhook") \
  --from-file=smtp-password=<(printf '%s' "$smtp_password") \
  --dry-run=client -o yaml | kubectl apply --server-side -f -
unset slack_webhook smtp_password

cp monitoring/alertmanagerconfig.yaml /tmp/nt548-lab3-alertmanagerconfig.yaml
```

Sửa bản sao trong `/tmp` với kênh Slack, địa chỉ gửi/nhận, SMTP host và username của nhóm, sau đó apply. Phần `receivers` đọc webhook và mật khẩu theo tên key trong Secret. Chart cấu hình Alertmanager nhận AlertmanagerConfig có label `release: monitoring`, còn route Slack và email chỉ nhận cảnh báo có label `lab=nt548-lab3`.

```bash
kubectl apply -f /tmp/nt548-lab3-alertmanagerconfig.yaml
```

Kiểm tra route `lab3-notifications` trên trang **Status** của Alertmanager. Nếu Operator đã tạo cấu hình mới mà route chưa được nạp, chạy `kubectl -n monitoring rollout restart statefulset/alertmanager-monitoring-alertmanager` và kiểm tra lại.

## 4. Tạo traffic và kiểm chứng cảnh báo

Mở port-forward trong một terminal riêng.

```bash
export KUBECONFIG="${TMPDIR:-/tmp}/nt548-lab3.kubeconfig"
kubectl -n lab3 port-forward svc/gateway 8080:8080
```

Trong terminal thứ hai, tạo traffic thành công rồi kiểm tra số liệu trên dashboard. Chờ qua ít nhất hai lần scrape để có dữ liệu rate.

```bash
for i in {1..45}; do
  curl -fsS http://127.0.0.1:8080/catalog >/dev/null
  curl -fsS http://127.0.0.1:8080/orders >/dev/null
  sleep 1
done
curl -fsS http://127.0.0.1:8080/metrics | grep '^lab3_http_'
```

Để kiểm tra `Lab3GatewayHighErrorRate`, tạm scale `orders` về 0 trên cluster lab. Tiếp tục gọi gateway để sinh HTTP 502. Cảnh báo dùng cửa sổ 2 phút, ngưỡng lỗi 20% và `for: 1m`.

```bash
kubectl -n lab3 scale deployment/orders --replicas=0
fault_end=$((SECONDS + 180))
while (( SECONDS < fault_end )); do
  curl -sS --max-time 4 -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/orders
  sleep 1
done
```

Mở `https://prometheus.lab.test:8443/alerts` để kiểm tra `Firing`, xem cảnh báo trên Alertmanager và xác nhận Slack cùng hộp thư đã nhận thông báo. Khôi phục `orders` rồi kiểm tra lại endpoint. `Lab3GatewayUnreachable` có thể kiểm chứng bằng cách tạm scale `gateway` về 0 ít nhất một phút và đưa về 1 sau khi quan sát cảnh báo. `Lab3NodeCPUHigh` theo dõi mức sử dụng CPU trên 85% trong hai phút.

```bash
kubectl -n lab3 scale deployment/orders --replicas=1
kubectl -n lab3 rollout status deployment/orders
curl -fsS --max-time 5 --retry 6 --retry-delay 2 --retry-all-errors \
  http://127.0.0.1:8080/orders
```

Khi chuẩn bị báo cáo, lưu bằng chứng target `UP`, ba trang HTTPS, hai dashboard, cảnh báo `Firing` và thông báo nhận được trên Slack và email. Chụp màn hình sau khi đã đối chiếu với kết quả thực tế của nhóm.
