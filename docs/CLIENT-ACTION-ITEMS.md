# DESITRADERPRO EA: Client Actions and Risk Register

**Date:** 10 December 2026
**Related:** [CLIENT-PROPOSAL-VM-DEPLOYMENT.md](./CLIENT-PROPOSAL-VM-DEPLOYMENT.md), `DESITRADERPRO-VM-Deployment-Guide.md`

This document lists what we need from the client, and the risks that remain after deployment. Items marked **Decision** need a written answer from the client before the VM build is signed off.

---

## Part A: Actions Needed from the Client

| ID | Action | Why it is needed | Decision or input required | Status |
|----|--------|------------------|----------------------------|--------|
| C1 | Supply the Android companion package, or the official download link | No APK is supplied with the current release. The phone cannot be tested without it. | Provide the file or link. If none is available, confirm that the phone-browser web-app route is acceptable. | Open |
| C2 | Choose the reboot sign-in method | The app and MT5 start only after the admin user signs in. | **Decision:** (a) sign in manually after each reboot (recommended, the current plan) or (b) Windows auto-logon. Auto-logon stores the Windows password on the VM. | Open |
| C3 | Confirm the backup storage location | Settings & Audit exports are plain SQLite files. They contain account metadata, positions, and audit history, but no plaintext broker passwords. The export is not encrypted in this build. | Name the storage location. It must be encrypted and access-controlled, and the list of people with access must be stated. | Open |
| C4 | Accept the restart procedure | Auto Bot authorization is cleared on app restart, worker reconnect, credential change, and risk-profile change. Trading then stays off until someone re-authorizes it. | **Decision:** accept re-authorization after each restart or reconnect as a standing procedure. Name the person responsible and their availability. | Open |
| C5 | Approve the Tailscale plan | The Personal plan is for individuals. Business use needs a paid plan. | **Decision:** approve the paid plan (Standard is budgeted at USD 8 per user per month). Confirm who owns the tailnet, and list the users to invite. | Open |
| C6 | Approve the Azure budget and region | Monthly cost is about USD 518 in Central India, or about USD 672 in Southeast Asia. | **Decision:** approve the monthly budget. Choose the region after broker latency tests. Grant Contributor access to the admin account. Name the billing contact. | Open |
| C7 | Provide broker demo accounts | Acceptance tests run on demo accounts first. | Provide the demo login, password, and exact server name for each broker (XM and Vantage). Live accounts are not used until Phase 7. | Open |
| C8 | Confirm credential custody | Broker passwords are protected with Windows DPAPI and are tied to the VM and the Windows user. A rebuild or a user change means passwords must be re-entered. | Confirm who holds the admin login and where it is stored (for example, a password manager). Accept re-entry after a rebuild. | Open |
| C9 | Confirm the software license | The license terms for the app and the companion are not yet confirmed. | Confirm the license terms with the vendor. | Open |
| C10 | Give written sign-off on demo results | Live trading needs a sign-off after the acceptance tests pass. | Written approval of the Phase 5 demo results before Phase 7. | Open |
| C11 | Give written approval for live accounts | Moving any account to live is a client decision. | Written approval, account by account. | Open |

---

## Part B: Risk Register

| ID | Risk | Impact | Mitigation | Owner |
|----|------|--------|------------|-------|
| R1 | The setup is not yet acceptance-tested. A clean Azure install, Android pairing over Tailscale, and execution with XM and Vantage from the VM are all untested. | Unknown failure modes could appear at go-live. | Run the Phase 5 acceptance tests on demo. Report the results to the client. No live trading before sign-off (C10). | Vendor |
| R2 | No Android APK is supplied with the current release. | The phone companion cannot be installed or tested. | Obtain the package (C1). Until then, use the phone-browser web-app route. | Client and vendor |
| R3 | Reboots need a signed-in user. | Trading is down until someone signs in after a reboot. | Choose the sign-in method (C2). A manual sign-in is the default. | Client |
| R4 | Broker credentials are machine-bound (Windows DPAPI). | A rebuilt VM or a changed Windows user means passwords must be re-entered. | Document the re-entry procedure in the runbook. Confirm credential custody (C8). | Vendor and client |
| R5 | Backup exports are not encrypted in this build. | Exported account data could be read if the file is copied to an unsafe location. | Store exports only in an encrypted, access-controlled location (C3). Encrypted backup archives are on the product backlog. | Client |
| R6 | Auto Bot authorization is cleared on restart, reconnect, credential change, and risk-profile change. | Trading stops until someone re-authorizes it. This is deliberate and protects against unattended trading. | Accept the restart procedure (C4). Keep the Auto Bot default as is. | Client |
| R7 | The Tailscale Personal plan is for individuals. | Using it for business may breach the plan terms. | Approve a paid plan (C5). | Client |
| R8 | Costs are in USD and Azure prices change. Backup and bandwidth figures are estimates. | The budget could be exceeded. | Verify in the Azure pricing calculator before signing (C6). Set a budget alert at 80%. | Client and vendor |
| R9 | Auto Bot and trading stay off after any restart. | Missed trades during a restart or reconnect. | Monitor the desktop and phone after each restart. Re-authorize only after the account checks pass. | Client |

---

## Part C: Review and Sign-off

| Field | Entry |
|-------|-------|
| Client contact | |
| Date requested | |
| Date answered | |
| Decisions C2, C4, C5, C6 recorded | |
| Written demo sign-off (C10) | |
