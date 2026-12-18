# PBAS Testing-Server-Only CI/CD Pipeline Guide

This guide documents PBAS's automated **Continuous Integration & Testing-Server Deployment (CI/CD)** pipeline across all 4 repositories, engineered specifically for a **campus-intranet VM with NO public IP** and **strict production isolation**.

---

## 1. Architecture & Safety Guarantees

```mermaid
flowchart LR
    Dev["Developer Push / PR"] --> CloudCI["GitHub Actions Cloud CI (ubuntu-latest)"]
    CloudCI -->|"Tests / Build FAIL"| Stop["Blocked — Nothing Deployed"]
    CloudCI -->|"PR or push to main (PASS)"| MainOnly["Green Check Only (Production stays 100% Manual)"]
    CloudCI -->|"Push to staging (PASS)"| VMDeploy["VM Intranet Deploy (Outbound HTTPS Only)"]
    VMDeploy --> Script["/home/dypiu/pbas_ci/deploy_test.sh"]
    Script --> Containers["ONLY *_test Containers (8002, 3002, 3006, 8082)"]
    Containers --> Health["25s curl Health Check (Auto-Rollback to :prev-test on Failure)"]
```

### Why This Works Without a Public IP
- The college VM's public IP can be **completely turned off** (campus Wi-Fi access only).
- **Zero inbound ports** (no inbound SSH port `22`, no public webhook listener) are ever required — both the **GitHub Self-Hosted Runner** (Mode A) and the **Intranet Auto-Poller** (Mode B) use **outbound HTTPS (`443`) only** to reach `github.com`.

### Hardcoded Production Isolation Rules
1. **Branch separation:**
   - **`staging`** → Runs Cloud CI (`pytest` / `vite build`), then **auto-deploys to the Testing Server**.
   - **`main`** → Runs Cloud CI only. **Production (`8000`, `3000`, `3007`, `8004`) is NEVER auto-deployed.**
2. **Pull Requests NEVER execute on the VM:**
   - Cloud CI runs on GitHub's disposable `ubuntu-latest` runner.
   - The `deploy-testing` job explicitly checks `github.event_name != 'pull_request' && github.ref == 'refs/heads/staging'`.
3. **Locked-down deploy script (`scripts/ci/deploy_test.sh`):**
   - Only accepts `backend`, `frontend`, `admin`, or `analytics`.
   - Hardcoded to `staging`, `.env.test`, `*_test` containers, and ports `8002 / 3002 / 3006 / 8082`.
   - Explicitly aborts if a container name does not end in `_test` or if any production port is referenced.
   - Uses `flock` locking so overlapping pushes queue cleanly.
   - Builds the new Docker image **before** stopping the running test container, tags the previous image as `:prev-test`, and **automatically rolls back** if the 25-second `curl` health check fails.

---

## 2. Repository Mapping

| Repo | Workflow File | Cloud CI Checks | Testing Container & Port |
| :--- | :--- | :--- | :--- |
| `Faculty_appraisal` | `.github/workflows/ci-cd-testing.yml` | `pytest -q` (full backend suite) | `faculty_appraisal_backend_test` (`:8002`) |
| `Appraisal-form-2.0` | `.github/workflows/ci-cd-testing.yml` | `npm ci && npm run build` | `faculty_appraisal_frontend_test` (`:3002`) |
| `pbas_admin` | `.github/workflows/ci-cd-testing.yml` | `npm ci && npm run build` | `pbas_admin_test` (`:3006`) |
| `Faculty_appraisal_Analytics` | `.github/workflows/ci-cd-testing.yml` | `pytest -q` + `frontend/ npm run build` | `faculty_appraisal_analytics_test` (`:8082`) |

---

## 3. One-Time VM Setup (Required for Both Modes)

SSH into the college VM (on campus Wi-Fi: `ssh dypiu@10.100.0.23`):

```bash
# 1. Pull latest scripts from Faculty_appraisal
cd /home/dypiu/Faculty_appraisal
git fetch origin
git pull origin main

# 2. Install locked-down CI scripts into /home/dypiu/pbas_ci
mkdir -p /home/dypiu/pbas_ci/logs /home/dypiu/pbas_ci/state
cp /home/dypiu/Faculty_appraisal/scripts/ci/deploy_test.sh /home/dypiu/pbas_ci/deploy_test.sh
cp /home/dypiu/Faculty_appraisal/scripts/ci/staging_auto_poller.sh /home/dypiu/pbas_ci/staging_auto_poller.sh
chmod 755 /home/dypiu/pbas_ci/deploy_test.sh /home/dypiu/pbas_ci/staging_auto_poller.sh

# 3. Ensure `dypiu` can run docker non-interactively (or configure restricted sudoers)
sudo usermod -aG docker dypiu
# Log out and back in once so the docker group takes effect, then verify:
docker ps

# 4. Ensure Appraisal-form-2.0 has .env.test pointing to the campus internal testing API
cat << 'EOF' > /home/dypiu/Appraisal-form-2.0/.env.test
VITE_API_BASE_URL=http://10.100.0.23:8002/api/v1
EOF

# 5. Smoke-test a manual staging deploy once
/home/dypiu/pbas_ci/deploy_test.sh backend
```

> **Important:** Make sure all 4 repos on the VM have their `.env.test` files configured before enabling automation (`Faculty_appraisal/.env.test`, `Appraisal-form-2.0/.env.test`, `pbas_admin/.env.test`, `Faculty_appraisal_Analytics/.env.test`).

---

## 4. Activating Automatic Staging Deployment (Choose Mode A or Mode B)

### Mode A (Recommended once Private College GitHub Account/Org Is Ready): Self-Hosted GitHub Runner

> **Security Rule:** Only register a GitHub Self-Hosted Runner on **Private** repositories (once the server admin migrates the 4 repos to the dedicated college GitHub organization/account). Never attach a self-hosted runner to a public repository.

1. On GitHub (College Org Settings → **Actions → Runners → New self-hosted runner** → Linux x64), copy the download + `./config.sh` commands.
2. On the VM:
   ```bash
   mkdir -p /home/dypiu/actions-runner && cd /home/dypiu/actions-runner
   # Download & extract the official GitHub runner tarball shown on the GitHub page, then configure:
   ./config.sh --url https://github.com/<COLLEGE_ORG_OR_REPO> \
     --token <RUNNER_TOKEN> \
     --name pbas-testing-vm \
     --labels pbas-testing \
     --unattended

   # Install & start as a persistent systemd service (auto-starts on VM reboot)
   sudo ./svc.sh install dypiu
   sudo ./svc.sh start
   sudo ./svc.sh status
   ```
3. In GitHub (**Org or Repo Settings → Secrets and variables → Actions → Variables**), add:
   - **`ENABLE_STAGING_RUNNER`** = `true`
   - *(Optional for Private `Faculty_appraisal_Analytics` full DB pytest in Cloud CI)*: Add a fine-grained read-only PAT as Secret **`CROSS_REPO_TOKEN`** with `Contents: Read` on `Faculty_appraisal`.

From that moment on, every push to `staging` runs Cloud CI first and — if green — immediately triggers `/home/dypiu/pbas_ci/deploy_test.sh <service>` on the VM!

---

### Mode B (Works Immediately Today — Even Before Private GitHub Migration!): Intranet Auto-Poller (`systemd` Timer)

If you want automatic `staging` deploys **right now** without installing a GitHub Runner (and safe even if repos are temporarily public):

```bash
# 1. Create systemd service
sudo tee /etc/systemd/system/pbas-staging-poller.service > /dev/null << 'EOF'
[Unit]
Description=PBAS Testing-Server Staging Auto-Poller
After=network-online.target docker.service

[Service]
Type=oneshot
User=dypiu
ExecStart=/home/dypiu/pbas_ci/staging_auto_poller.sh
EOF

# 2. Create 2-minute timer
sudo tee /etc/systemd/system/pbas-staging-poller.timer > /dev/null << 'EOF'
[Unit]
Description=Poll PBAS staging branches every 2 minutes

[Timer]
OnBootSec=1min
OnUnitActiveSec=2min
Unit=pbas-staging-poller.service

[Install]
WantedBy=timers.target
EOF

# 3. Enable and start timer
sudo systemctl daemon-reload
sudo systemctl enable --now pbas-staging-poller.timer
sudo systemctl list-timers | grep pbas-staging
```

*(When you later switch to Mode A's GitHub Self-Hosted Runner, disable Mode B with `sudo systemctl disable --now pbas-staging-poller.timer` so both don't run together.)*

---

## 5. Daily Developer Workflow (`staging` → `main` → Production)

1. **Test new work on the Testing Server (automatic):**
   ```bash
   git checkout staging
   git merge main          # or commit your feature directly on staging
   git push origin staging
   ```
   - GitHub Actions runs tests/build in the cloud.
   - Testing Server automatically rebuilds ONLY the `*_test` container and runs health checks.
   - Verify on campus Wi-Fi (`http://10.100.0.23:3002`, `:3006/panel/`, `:8082/Analytics`, `:8002`).
   - *(Optional)* Run the automated 54-check staging E2E suite:
     ```bash
     cd Faculty_appraisal
     python scripts/test_server_e2e.py --host http://10.100.0.23
     ```
2. **Promote verified changes to Production (manual & controlled):**
   - Open a PR from `staging` → `main` on GitHub (Cloud CI verifies tests/build pass on `main`).
   - Merge PR into `main` (nothing deploys to production automatically).
   - When ready for a production release, trigger the 10-minute **Maintenance Alert** in `pbas_admin`, take a PostgreSQL backup, and run the manual production rebuild commands in `Docs/TESTING_AND_DEPLOYMENT_RUNBOOK.md`.

---

## 6. Troubleshooting & Rollback

- **View testing deploy logs:**
  ```bash
  tail -n 80 /home/dypiu/pbas_ci/logs/backend.log
  ```
- **Manual instant rollback to previous testing image:**
  ```bash
  docker tag faculty_appraisal_backend:prev-test faculty_appraisal_backend:test
  docker rm -f faculty_appraisal_backend_test
  # Re-run the docker run command from TESTING_AND_DEPLOYMENT_RUNBOOK.md
  ```
- **Migrating to the new College GitHub account later:**
  - Just update `git remote set-url origin <NEW_COLLEGE_GITHUB_URL>` in each of the 4 repo folders on the VM — all workflows use `${{ github.repository_owner }}` with zero hardcoded personal usernames!
