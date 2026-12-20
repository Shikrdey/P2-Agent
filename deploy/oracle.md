# Oracle Cloud Always Free (free forever)

**What you get:** "Always Free" machines that never expire: an Arm machine (in mid-2026 Oracle cut the free Arm limit
to 2 CPUs and 12 GB in total) and up to two tiny AMD machines (1 GB each). A card is needed only to verify you;
Always Free resources are not charged. Check https://www.oracle.com/cloud/free/ for the current terms.

## A. Make the account (15 minutes)
1. Go to https://www.oracle.com/cloud/free/ → **Start for free**.
2. Email, country (India), name. Then verify the email.
3. **Home Region:** choose one near you, e.g. **India West (Mumbai)** or **India South (Hyderabad)**.
   It can't be changed later, and Always Free machines exist only in your home region.
4. Add a card for verification (a small temporary hold may appear and is released). Finish sign-up.
   Account creation can take a few minutes to an hour; you get an email when it's ready.

## B. Create the server (5 minutes)
1. Sign in at https://cloud.oracle.com → menu ☰ → **Compute** → **Instances** → **Create instance**.
2. Name: `tg-agent`.
3. **Image and shape** → **Edit**:
   - **Change image** → **Canonical Ubuntu** → **24.04** (or 22.04) → Select. (Not "Oracle Linux".)
   - **Change shape** → **Ampere** → **VM.Standard.A1.Flex**, 1 OCPU, 6 GB memory (it says *Always Free-eligible*).
     If you later get **Out of capacity**: choose **Specialty and previous generation** → **VM.Standard.E2.1.Micro**
     (also Always Free; 1 GB is enough, the setup adds swap).
4. **Networking**: keep the defaults (create a new virtual cloud network with a public subnet) and make sure
   **Assign a public IPv4 address** is on.
5. **Add SSH keys** → **Generate a key pair for me** → click **Save private key** (a file like
   `ssh-key-2026-12-14.key` downloads; keep it: Oracle shows this only once).
6. Boot volume: keep the default. Click **Create**.
7. When the status is **Running**, copy the **Public IP address**. User name: `ubuntu`.

## C. Deploy
```bash
bash scripts/deploy.sh ubuntu@<PUBLIC-IP> <path-of-the-downloaded-ssh-key-....key>
```
Tell the AI (if an AI is deploying) 3 things: *the platform*, *the Public IP*, and *where the key file downloaded*
(Windows: in Downloads, right-click the file → **Copy as path**, and paste that). Never open the key file or paste
what is inside it. User name on Oracle (Ubuntu image): `ubuntu`.

## D. Good to know
- **Idle reclaim:** Oracle may reclaim Always Free machines that stay almost idle for a week (very low CPU, network
  and memory use). The agent is mostly idle. Upgrading the account to **Pay As You Go** (Billing → Upgrade) removes
  this risk, and Always Free resources stay free; set a budget alert if you do.
- When P2 is over: Instances → `tg-agent` → **More actions** → **Terminate** → tick **Permanently delete the attached boot volume**.
