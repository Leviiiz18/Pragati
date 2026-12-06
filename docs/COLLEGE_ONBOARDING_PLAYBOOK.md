# Pragati by KalpKrafts — College Deployment & Onboarding Playbook

This operational runbook guides KalpKrafts deployment engineers and college IT administrators from a fresh cloud instance to a live, audit-ready campus rollout.

---

## 1. Single-Tenant Infrastructure Setup (Per College)

Pragati is deployed as an **isolated single-tenant instance per college** (dedicated app container + dedicated PostgreSQL database + dedicated S3/R2 prefix).

### Required Cloud Services
| Component | Recommended Providers | Purpose |
| :--- | :--- | :--- |
| **Web Runtime** | Render / Railway / AWS ECS / Cloud Run | Runs `gunicorn wsgi:app --workers 2 --timeout 120` (~150 MB RAM with lean `requirements.txt`) |
| **Database** | Managed PostgreSQL 15+ (Neon, Supabase, RDS, Render Postgres) | Primary relational store with daily automated encrypted backups & PITR |
| **Redis** | Upstash / Managed Redis | Distributed rate limiting (`REDIS_URL`) across Gunicorn workers |
| **Object Storage** | Cloudflare R2 / AWS S3 / DigitalOcean Spaces | Private storage for lecture notes, submissions, and concern proofs |
| **Transactional Email** | Resend / AWS SES / Postmark SMTP | Welcome credentials, password resets, activation keys, and `<75%` alerts |
| **Monitoring** | Sentry (`SENTRY_DSN`) + UptimeRobot/BetterStack on `/health` | Real-time exception alerts & uptime SLA tracking |

### Environment Variables
Copy `.env.example` and configure all required production variables before first boot:
- `FLASK_ENV=production`
- `SECRET_KEY` (64-char random hex; startup fails fast if weak/unset)
- `MASTER_ACTIVATION_KEY` (unique key per deployment; startup fails fast if default)
- `DATABASE_URL=postgresql://...`
- `REDIS_URL=redis://...`
- `AUTO_SEED=false`, `AUTO_CREATE_TABLES=false`, `DEMO_AUTOFILL_ENABLED=false`, `PUBLIC_REGISTRATION_ENABLED=false`
- `SESSION_COOKIE_SECURE=true`, `REMEMBER_COOKIE_SECURE=true`
- `S3_BUCKET`, `S3_ENDPOINT_URL`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `S3_PREFIX=<college-code>/`
- `MAIL_HOST`, `MAIL_PORT`, `MAIL_USERNAME`, `MAIL_PASSWORD`, `MAIL_FROM`, `KALPKRAFTS_NOTIFY_EMAIL`
- Optional: `PLATFORM_ADMIN_ALLOWED_IPS` (comma-separated office/VPN IPs for `/platform/*`)

---

## 2. First-Time Provisioning Commands

Run these once against the production instance after environment variables are set:

```bash
# 1. Apply Alembic database migrations from scratch
flask --app wsgi:app db upgrade

# 2. Initialize the college identity & first Institutional Super Admin (no demo accounts)
flask --app wsgi:app init-college \
  --name "St. Joseph Engineering College" \
  --code "SJEC" \
  --domain "sjec.ac.in" \
  --address "Mangaluru, Karnataka, India" \
  --admin-name "Dr. Principal Name" \
  --admin-email "principal@sjec.ac.in" \
  --admin-password "TempStrongPassword2026"

# 3. Create KalpKrafts Platform Master Admin for /platform/dashboard
flask --app wsgi:app create-platform-admin \
  --email "ops@kalpkrafts.com" \
  --password "MasterStrongPassword2026" \
  --name "KalpKrafts Platform Ops"
```

Verify health probe:
```bash
curl -fsS https://<college-subdomain>/health
# Expected: {"database":"ok","status":"ok","storage":"s3"}
```

---

## 3. Ordered Campus Data Migration Sequence

Always load institutional data in this exact order so dropdowns and auto-enrollment link automatically:

1. **Academic Term** — Sign in as Institutional Super Admin → **Compliance** (`/super_admin/compliance`) → create and activate the current term (e.g., `2026-27 Odd Semester` / `AY26-ODD`).
2. **Departments & Degree Programs** — Create all Departments (e.g., `CSE`, `ECE`, `MGT`) and Courses (`UCA`, `BTECH-CS`, `MBA`) from **Dashboard**.
3. **Subjects & Syllabus Structure** — Ensure subjects for each Course + Semester (`1`–`8`) are populated so students auto-enroll on import.
4. **Faculty & HOD Bulk Onboarding** — Go to **Faculty & HODs** (`/super_admin/faculty`) → click **Bulk Onboard (Excel)** → download the live `.xlsx` template (pre-loaded with valid Department dropdowns) → fill and upload. HOD rows automatically link to their Department.
5. **Student Bulk Enrollment** — Go to **Students** (`/super_admin/students`) → click **Bulk Enrol (Excel)** → download the live `.xlsx` template (pre-loaded with Department & Course Code dropdowns) → fill and upload. Every enrolled student gets a sequential Registration ID, auto-linked semester subjects, and `must_change_password=True` on first sign-in.
6. **Timetables** — HODs verify faculty subject allocations and weekly timetable slots.

---

## 4. Recommended 2-Week Shadow Pilot Plan

Before full-campus cutover, run a low-risk pilot with **1 department / 1 semester batch**:

- **Week 1 (Shadow Attendance & Notes):** Faculty mark 60-second attendance in Pragati alongside existing registers; upload Unit 1–2 notes into Course Vaults. Verify students can sign in, set personal passwords, view live attendance %, and download notes on mobile.
- **Week 2 (Reconciliation & Compliance Check):** At end of Week 2, export **Attendance Shortage Roster (`<75%`)** and **Hall Ticket Eligibility Sheet** from `/super_admin/compliance` and reconcile 100% against paper registers. Review `/super_admin/audit-logs` with the Principal/HOD.
- **Cutover Sign-Off:** Retire paper attendance registers for pilot batch, then bulk-import remaining departments.

---

## 5. Role Quick-Start Reference

- **KalpKrafts Platform Master (`/platform/dashboard`):** Issues/revokes campus activation keys, configures instance college metadata, and provisions Institutional Super Admins.
- **Principal / Super Admin (`/super_admin/dashboard`):** Bulk enrolls students & faculty via Excel, runs end-of-semester Bulk Rollover & Alumni Graduation, downloads NAAC/NBA/Shortage/Hall Ticket compliance packs, dispatches `<75%` alerts, and audits `/super_admin/audit-logs`.
- **Head of Department (`/hod/dashboard`):** Supervises department faculty, subjects, timetable, and low-attendance student interventions.
- **Teaching Faculty (`/faculty/dashboard`):** Takes 60-second class attendance, publishes Unit 1–5 course files & assignments, and grades student submissions.
- **Students (`/student/dashboard`):** Tracks real-time 75% attendance status & recovery guidance, views daily schedule & CIA marks, submits assignments, and raises attendance concerns with supporting proof.

---

## 6. Operational Backup & Support Checklist (Pre-Go-Live)

- [ ] Confirm automated daily encrypted PostgreSQL snapshots are enabled (minimum 30-day retention).
- [ ] Run at least **one tested restore drill** into a staging database and verify row counts + login.
- [ ] Verify S3/R2 bucket has **Block Public Access** enabled (all files served strictly via short-lived pre-signed URLs through `/files/...`).
- [ ] Configure uptime monitor alerting on `GET /health` (1-minute interval) and Sentry email/Slack alerts.
- [ ] Share exam-week priority support contact (`contact@kalpkrafts.com`) and Grievance Officer contact (`grievance@kalpkrafts.com`) with the Principal's office.
