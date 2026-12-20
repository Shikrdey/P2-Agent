# AWS Free plan (credits, about 6 months)

**What you get:** since July 2025 new AWS accounts get a **Free plan** with free credits (US$100, and up to US$100
more for trying services). The Free plan ends after about 6 months or when the credits run out; then AWS closes the
account unless you upgrade. That's enough for P2. A card is needed to verify you. Check https://aws.amazon.com/free.

## A. Make the account (15 minutes)
1. Go to https://aws.amazon.com/free → **Create a free account**.
2. Email, account name, password (keep it to yourself), then verify the email.
3. Choose the **Free plan**. Add a card for verification and verify your phone. Support plan: **Basic (free)**.
4. Sign in to the console as the **root user** with that email.
5. Recommended: search **Budgets** → **Create budget** → **Zero spend budget** (emails you if anything costs money).

## B. Create the server (5 minutes)
1. Top right, pick the region **Asia Pacific (Mumbai) ap-south-1**.
2. Search **EC2** → **Launch instance**:
   - Name: `tg-agent`.
   - Application and OS image: **Ubuntu** → **Ubuntu Server 24.04 LTS** (it says *Free tier eligible*).
   - Instance type: **t3.micro** (or whichever one is marked *Free tier eligible*).
   - Key pair → **Create new key pair** → name `tg-agent`, type **ED25519** (or RSA), format **.pem** → Create.
     The file `tg-agent.pem` downloads (keep it: AWS gives it only once). Leave it in Downloads: the deploy script
     copies it to a safe place by itself.
   - Network settings: **Allow SSH traffic from** → **Anywhere** (only your key can log in) or **My IP**
     (safer, but you must update it when your home IP changes). No HTTP/HTTPS needed.
   - Storage: **20 GiB gp3**.
3. **Launch instance** → **View all instances**. When the state is **Running**, copy the **Public IPv4 address**.
   User name: `ubuntu`.

## C. Deploy
```bash
bash scripts/deploy.sh ubuntu@<PUBLIC-IP> <path-of-the-downloaded-tg-agent.pem>
```
Tell the AI (if an AI is deploying) 3 things: *the platform*, *the Public IP*, and *where the key file downloaded*
(Windows: in Downloads, right-click the file → **Copy as path**, and paste that). Never open the key file or paste
what is inside it. User name on AWS (Ubuntu image): `ubuntu`.
(Creating the VM by clicks is the safest path on AWS: no access keys are needed at all.)

## D. Good to know
- The public IP changes after a stop/start: run `deploy.sh` again with the new IP (or attach an Elastic IP).
- Check credits: console → **Billing and Cost Management** → **Credits**.
- When P2 is over: EC2 → Instances → `tg-agent` → **Instance state** → **Terminate** (the disk is deleted with it).
  Then delete the key pair (EC2 → Key pairs).
