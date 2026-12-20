# Google Cloud e2-micro (free forever, US regions)

**What you get:** one small **e2-micro** machine per month free, forever, but only in **us-west1 (Oregon),
us-central1 (Iowa) or us-east1 (South Carolina)**, with a 30 GB standard disk. New accounts also get a 90-day
US$300 trial credit. A card is needed to verify you. Check https://cloud.google.com/free for the current terms.
(The server being in the US is fine: Telegram and the LLMs are reached over the internet either way.)

## A. Make the account (10 minutes)
1. Go to https://console.cloud.google.com and sign in with a Google account.
2. Click **Activate** / **Start free**, accept the terms, add a card for verification. Choose an individual account.
3. A project is created for you ("My First Project" is fine).

## B. Create the server (5 minutes)
1. Menu ☰ → **Compute Engine** → **VM instances** (click **Enable** if it asks to enable the API; wait a minute).
2. **Create instance**:
   - Name: `tg-agent`. Region: **us-central1 (Iowa)** (or us-west1 / us-east1), any zone.
   - Machine configuration: **E2** → Machine type **e2-micro**.
   - **OS and storage** → **Change** → Operating system **Ubuntu**, version **Ubuntu 24.04 LTS (x86/64)**,
     boot disk type **Standard persistent disk**, size **30** GB → Select.
   - **Security** → **Manage access** → **Add item** (SSH keys) → paste the line the AI gives you.
     (Google is the only platform here that doesn't hand out a key file. So the AI makes one on your laptop with
     `ssh-keygen -t ed25519 -f ~/.ssh/tg-agent -N "" -C tgagent` and shows you its PUBLIC line, `ssh-ed25519 AAAA... tgagent`,
     which is safe to paste. Google uses the last word, `tgagent`, as your user name.)
   - Firewall: leave all boxes empty (no web ports needed).
3. **Create**. When the green tick appears, copy the **External IP**.

## C. Deploy
```bash
bash scripts/deploy.sh tgagent@<EXTERNAL-IP> ~/.ssh/tg-agent
```
Tell the AI (if an AI is deploying): *platform Google Cloud* and the *External IP*. It already knows the key
(`~/.ssh/tg-agent`, it made it) and the user name (`tgagent`).

### Optional: let the AI create the VM with gcloud
Install the CLI (https://cloud.google.com/sdk/docs/install), then **you** run `gcloud auth login` (a browser opens;
you sign in there) and `gcloud config set project <your-project-id>`. The AI can then run:
```bash
gcloud services enable compute.googleapis.com
gcloud compute instances create tg-agent --zone=us-central1-a --machine-type=e2-micro \
  --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud \
  --boot-disk-size=30GB --boot-disk-type=pd-standard \
  --metadata=ssh-keys="tgagent:$(cat ~/.ssh/tg-agent.pub)"
gcloud compute instances describe tg-agent --zone=us-central1-a --format='get(networkInterfaces[0].accessConfigs[0].natIP)'
```

## D. Good to know
- Stay inside the free tier: one e2-micro, a standard disk up to 30 GB, one of the 3 US regions.
- The external IP can change if you stop and start the VM: run `deploy.sh` again with the new IP.
- When P2 is over: VM instances → `tg-agent` → ⋮ → **Delete** (the boot disk is deleted with it by default).
