# DESITRADERPRO EA: Azure VM Deployment Proposal

**Date:** 10 December 2026
**Scope:** Hosting DESITRADERPRO EA (Windows desktop app and Android companion) on a Windows Server VM in Microsoft Azure, with private access through Tailscale.

---

## 1. Summary

DESITRADERPRO EA runs on Windows. It controls MetaTrader 5 (MT5) through Windows-only components and stores broker credentials with Windows DPAPI. It therefore runs on a Windows Server VM, not on Linux or in Docker.

The proposed setup:

- One Windows Server 2022 VM in Azure (8 vCPU, 32 GiB RAM).
- No public inbound ports. Access is only through Tailscale, a private encrypted network.
- The desktop app is used over Remote Desktop. The Android phone uses a companion app for monitoring and emergency controls.
- The app and the companion start automatically when the admin user signs in.

**Estimated total: about USD 518 per month** (Central India region, see Section 2).

---

## 2. Monthly Cost Estimate

All figures are in USD, per month, for 730 hours. Taxes, currency conversion, and broker fees are not included.

| # | Item | Basis | Est. monthly cost (USD) |
|---|------|-------|------------------------:|
| 1 | Azure VM `Standard_D8as_v5` (8 vCPU, 32 GiB), Windows Server 2022 Datacenter Azure Edition, pay-as-you-go | USD 0.59 per hour x 730 h. The Windows license is included in the price. | 430.70 |
| 2 | OS disk, 256 GiB Premium SSD LRS (P15) | Azure retail price | 38.01 |
| 3 | Static public IP (Standard SKU) | USD 0.005 per hour x 730 h. Used for outbound access only. No inbound ports are opened. | 3.65 |
| 4 | Azure Backup for the VM (daily) | Estimate: about USD 10 for the protected instance plus about USD 15 for backup storage. Confirm in the Azure pricing calculator. | 25.00 |
| 5 | Outbound bandwidth | Estimate. The first 100 GB per month of outbound data is free. | 5.00 |
| 6 | Tailscale (2 users, Standard plan) | USD 8 per user per month | 16.00 |
| 7 | Azure budget alert and Cost Management | Included in Azure | 0.00 |
| 8 | DESITRADERPRO EA app and Android companion | Software supplied by the vendor. Confirm the license terms with the vendor. | To be confirmed |
| 9 | MetaTrader 5 terminal | Free from each broker's official installer | 0.00 |
| | **Estimated total (Central India)** | | **about 518.36** |

**Annual estimate:** about USD 6,220.

### Region comparison

The client's Azure setup guide says to choose the region based on the broker connection latency. Compute is the largest cost, so the region choice has a large effect.

| Region | VM compute (USD per hour) | Estimated total per month (USD) |
|--------|--------------------------:|--------------------------------:|
| Central India (baseline) | 0.59 | about 518 |
| Southeast Asia | 0.80 | about 672 (disk, backup, and bandwidth estimated as above) |

### Ways to reduce cost (not included in the total above)

- **Right-size the VM after testing.** The vendor does not claim capacity for a given number of MT5 accounts. Test with the real number of accounts, then decide whether a smaller size is enough.
- **Reserved instance.** A 1-year or 3-year commitment lowers the compute price. Price it in the Azure calculator once the size is confirmed.
- **Do not use Spot or Low Priority VMs.** Azure can evict them at any time, which is unsafe for trading.
- **Do not enable auto-shutdown.** The trading app and MT5 must run continuously.

---

## 3. Tools and Why We Use Them

| Tool | Purpose | Why this tool |
|------|---------|---------------|
| **Microsoft Azure: Windows Server 2022 VM** | Hosts the app and MT5 | The app and MT5 are Windows-only. Azure provides the VM, disks, backup, and cost controls. The Windows license is included in the VM price. |
| **Azure Premium SSD (OS disk)** | Storage for the OS, the app database, and MT5 data | Fast disk for the MT5 terminals and the SQLite database. |
| **Azure Backup** | Daily VM backup | Recovers the VM if it fails or is damaged. |
| **Azure Cost Management budget alert** | Warns when spending approaches the approved limit | Gives early warning before the monthly budget is exceeded. |
| **Azure static public IP** | Outbound internet access for brokers and Tailscale | Needed for outbound connections only. Public inbound ports stay closed. |
| **Tailscale** | Private network between the VM, the operator PC, and the phone | Avoids opening public ports to the internet. MagicDNS and HTTPS certificates give the phone a trusted HTTPS address. Works on Windows and Android. |
| **`tailscale serve`** | Publishes the companion over HTTPS on the private network | Exposes only the restricted companion port (8766). The full operator console (8765) is never published. |
| **Windows Remote Desktop (over Tailscale)** | Operator access to the desktop app | Standard, built into Windows. Only reachable through the private network. |
| **Windows Task Scheduler** | Starts the desktop app and companion at sign-in | The project's deployment notes warn against running MT5 as a Windows service, because services run without a desktop session. |
| **MetaTrader 5 (broker's official installer)** | Trading terminal for each broker account | The app needs an installed `terminal64.exe`. It creates a separate copy for each account. The terminal is free from the broker. |
| **DESITRADERPRO EA desktop app** | Trading control, account setup, and monitoring | Main application. |
| **DESITRADERPRO EA companion (same program, `--companion` mode)** | Phone access with restricted controls | Allows viewing data, pausing entries, and activating the kill switch from the phone. It cannot add accounts, arm trading, or change risk settings. |
| **Android Chrome (PWA) and Tailscale Android app** | Phone access to the companion | No separate Android build is supplied yet. See Section 6. |
| **PowerShell** | Runs the companion and the Tailscale commands | Built into Windows. |

### Why not Docker on Linux

- Broker credentials are protected with Windows DPAPI. The app refuses to store them on any other operating system.
- MT5 runs as Windows terminals, one per account. These cannot run natively on Linux.
- Running MT5 under Wine or in a Windows container is not supported by the project. It would need a rewrite and separate testing before any live use.

---

## 4. Procedure

### Phase 0: Preparation (before spending)

1. Approve the monthly budget (Section 2).
2. Confirm the Azure subscription and that the admin account has the Contributor role.
3. Create the Tailscale account (the client's invitation is required for shared access).
4. Create demo accounts at each broker and record the exact server names.
5. Choose the Azure region by testing broker connection latency from each candidate region.

### Phase 1: Azure VM

1. Create the VM: Windows Server 2022 Datacenter Azure Edition, Gen 2, with Desktop Experience.
2. Size `Standard_D8as_v5`, 256 GiB Premium SSD OS disk.
3. Set auto-shutdown to off.
4. Set the Azure budget alert at about 80% of the approved monthly budget.

### Phase 2: Private access

1. Open a temporary RDP rule limited to the operator's IP.
2. Connect by RDP and install Tailscale on the VM. Enable **Run Unattended**.
3. Install Tailscale on the operator PC and approve both devices.
4. Confirm RDP works over the Tailscale address.
5. Delete the temporary public RDP rule. Confirm all inbound public ports are closed.

### Phase 3: Install the app and brokers

1. Install each broker's official MT5 on the VM.
2. Install DESITRADERPRO EA using the installer. Use the same Windows admin user for the desktop app and the companion.
3. Add each demo account in the app: enter the login, password, server, and the broker's `terminal64.exe`. Keep the account in read-only mode.
4. Confirm each account's login, server, and mode match the broker records. Subscribe to the needed symbols. Check quotes, history, and positions.

### Phase 4: Phone companion and auto-start

1. Set a separate companion password in **Settings → Audit**.
2. Enable MagicDNS and HTTPS certificates in the Tailscale admin console.
3. Run `tailscale serve --bg http://127.0.0.1:8766` on the VM and note the HTTPS address.
4. Start the companion: `DESITRADERPRO-EA.exe --companion --origin "<HTTPS address>"`.
5. Create two Task Scheduler tasks, both triggered **At log on**: one for the desktop app and one for the companion.
6. On the Android phone, install Tailscale and the companion (PWA), then sign in with the companion password.

### Phase 5: Acceptance tests (demo only)

1. **RDP disconnect test:** disconnect (not sign out), wait 3 minutes, reconnect. Confirm the app and companion are still running and quotes are current.
2. **Broker reconnect test:** disconnect and reconnect both accounts. Confirm quotes resume.
3. **Companion test:** confirm the phone shows the same account data as the desktop, and that pause and kill switch work.
4. **Reboot test:** restart the VM. Sign in. Confirm the app and companion start automatically. Confirm Auto Bot is off until it is re-authorized manually.
5. **Backup test:** confirm a daily backup completes and test a restore once.

### Phase 6: Handover and sign-off

1. Hand over the runbook (VM address, admin access, app location, backup schedule, support contacts).
2. Walk the client through daily operation and emergency steps.
3. Obtain written sign-off on the demo results before any live trading.

### Phase 7: Live trading (only after sign-off)

1. Confirm the full set of acceptance tests in Phase 5 passed on demo.
2. Move accounts to live only with the client's written approval.
3. Monitor both accounts for the first 1–2 hours.
4. Keep the phone companion available for pause and kill switch during the first weeks.

### Phase 8: Ongoing operation

- Check backups daily and the budget alert monthly.
- After each restart or broker reconnect, re-authorize Auto Bot in the desktop app.
- Review costs monthly against the approved budget.

---

## 5. Responsibilities

| Party | Responsibility |
|-------|----------------|
| Client | Azure subscription and budget approval, broker demo and live accounts, written sign-off, live trading decisions |
| Vendor (us) | VM setup, Tailscale setup, app installation, Task Scheduler setup, acceptance tests, runbook, handover, support period |
| Brokers | Account terms, server names, MT5 installers |

---

## 6. Risks and Open Items

The full risk register and the list of client actions are in [CLIENT-ACTION-ITEMS.md](./CLIENT-ACTION-ITEMS.md). Summary:

- **Client decisions needed:** Android companion package (C1), reboot sign-in method (C2), backup storage location (C3), restart procedure for Auto Bot (C4), Tailscale paid plan (C5), Azure budget and region (C6).
- **Vendor work before go-live:** acceptance tests on demo for a clean Azure install, Android pairing over Tailscale, and XM and Vantage execution from the VM (R1).
- **Ongoing:** credentials are tied to the VM and Windows user (R4); Auto Bot clears on restart and reconnect (R6); cost figures must be verified before signing (R8).

---

## 7. Sources and Assumptions

- Azure retail prices (VM, disks, static IP, backup) retrieved from the Azure Retail Prices API on 10 December 2026. Backup and bandwidth figures are estimates.
- Tailscale plans from [tailscale.com/pricing](https://tailscale.com/pricing).
- The VM is priced at 730 hours per month, pay-as-you-go, with no reserved instance.
- The client's Azure setup guide and the DESITRADERPRO EA product manual are the reference documents.
- The step-by-step deployment is in the companion guide, `DESITRADERPRO-VM-Deployment-Guide.md`.
