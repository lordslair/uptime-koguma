# Deploying uptime-koguma on Kubernetes

One pod does everything (checks + API + static page). Manifests in this folder:

| File | Content |
|---|---|
| `configmap.yaml` | `config.yml` served to the container (edit your services here) |
| `deployment.yaml` | Deployment, probes (`/api/health`, `/api/ready`), resource limits |
| `service.yaml` | Service (port 80 → 8000) and the `koguma-data` PVC |
| `ingress.yaml` | Optional Ingress with a placeholder host |

## Steps

1. **Build and push the image** (no public image yet):

   ```bash
   docker build -t ghcr.io/<you>/uptime-koguma:latest .
   docker push ghcr.io/<you>/uptime-koguma:latest
   ```

   Then set the image in `deployment.yaml` (default: `ghcr.io/your-user/uptime-koguma:latest`).

2. **Edit `configmap.yaml`** with your services.

3. **Apply**:

   ```bash
   kubectl apply -f docs/k8s/
   ```

4. **Test**:

   ```bash
   kubectl port-forward svc/koguma 8080:80
   # open http://localhost:8080
   ```

## Notes

- Exactly **1 replica**: checks are in-memory asyncio tasks, not shared state; a second replica would duplicate checks (harmless but wasteful) and double-write rows.
- The `data` PVC holds the SQLite database (WAL files included); keep `ReadWriteOnce` and do not share it across pods.
- The container runs as non-root (uid 1000); the PVC gets `fsGroup: 1000` so it stays writable.
- Config changes: `kubectl rollout restart deployment/koguma` after editing the ConfigMap (the in-container hot reload watches the mounted file, but kubelet syncs ConfigMaps with a delay — a restart is the deterministic path).
