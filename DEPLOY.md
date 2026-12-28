# Deploying to AWS (Mumbai)

Do this **after market hours, with no open positions or pending orders**.
Replace `trade.yourdomain.com` with your subdomain.

## 0. Secure your Angel One access first
Your API key was exposed, so delete that app at smartapi.angelone.in and create a new one in step 4.
If your PIN or TOTP secret appeared in anything you shared, change those too.

## 1. AWS account
1. Sign up at aws.amazon.com. New customers get the free plan and credits.
2. Turn on MFA for the account (top-right name > Security credentials).
3. Billing and Cost Management > Budgets > create a monthly cost budget of $20 with email alerts.
4. Top-right region selector: **Asia Pacific (Mumbai) ap-south-1**. Stay in it for every step.

You do not need AWS access keys for this setup. Do not create any.

## 2. Server
1. EC2 > Launch instance. Name `angel-trader`.
2. Image: Ubuntu Server 24.04 LTS (x86). Type: t3.small (2 GB), or the closest one your plan allows.
3. Key pair: create new, download the `.pem` file and keep it safe.
4. Network settings, allow: SSH (22) from **My IP** only; HTTP (80) and HTTPS (443) from anywhere.
   Never open port 8501.
5. Storage 20 GB. Launch.

## 3. Static IP (AWS calls it "Elastic IP")
1. EC2 > left menu > Network & Security > **Elastic IPs** > Allocate Elastic IP address.
2. Select it > Actions > Associate > choose `angel-trader`.
3. The address shown in that list is your static IP. A public IP costs a little, even on credits.
4. At your domain provider, add an **A record**: `trade` -> that IP.

## 4. New Angel One API app
1. smartapi.angelone.in > sign in > My Apps > create a new app.
2. Redirect URL: `https://trade.yourdomain.com`
3. Primary static IP: your Elastic IP. (Angel One limits how often this can be changed.)
4. Copy the new API key. Your client ID, PIN and TOTP secret go in `.env` on the server.
5. Your laptop has a different IP, so it can no longer place orders with this app.
   Use the laptop only with `LIVE_ORDERS=no`.

## 5. Google sign-in
1. console.cloud.google.com > create a project.
2. Google Auth Platform: fill in the app name and your email. Audience: External. Add yourself as a test user.
3. Clients > Create client > Web application.
4. Authorised redirect URI: `https://trade.yourdomain.com/oauth2callback`
5. Keep the client ID and client secret.

## 6. Upload the project
In PowerShell, in the folder holding the `.pem` and the zip:

    scp -i key.pem angel_trader_final.zip ubuntu@YOUR_IP:~
    ssh -i key.pem ubuntu@YOUR_IP

If Windows says the key file permissions are too open:

    icacls key.pem /inheritance:r /grant:r "$($env:USERNAME):R"

On the server:

    sudo apt update && sudo apt upgrade -y
    sudo apt install -y python3-venv unzip caddy
    sudo timedatectl set-timezone Asia/Kolkata
    unzip angel_trader_final.zip && mkdir -p data
    cd angel_dashboard
    python3 -m venv .venv
    .venv/bin/pip install -r requirements.txt
    .venv/bin/python -m unittest discover tests

## 7. Environment variables
"Setting environment variables in AWS" here simply means a `.env` file on the server.

    cp .env.example .env
    nano .env          # Ctrl+O, Enter to save; Ctrl+X to exit

Server values: `LIVE_ORDERS=no`, `AUTH_MODE=google`, `ALLOWED_EMAILS=` your Gmail,
`DATA_DIR=/home/ubuntu/data`, `HISTORY_FILE=/home/ubuntu/data/angel_trade_history.json`,
`DYNAMO_TABLE=angel-trader`.

    cp .streamlit/secrets.toml.example .streamlit/secrets.toml
    python3 -c "import secrets; print(secrets.token_hex(32))"    # cookie_secret
    nano .streamlit/secrets.toml
    chmod 600 .env .streamlit/secrets.toml

## 8. DynamoDB (NoSQL key-value/document database; not S3 object storage, not RDS)
1. DynamoDB > Create table. Name `angel-trader`, partition key `pk` (String), sort key `sk` (String).
   Capacity: On-demand.
2. Open the table, copy its ARN.
3. IAM > Roles > Create role > AWS service > EC2. Skip the ready-made policies, name it `angel-trader-ec2`.
4. Open the role > Add permissions > Create inline policy > JSON:

    {"Version": "2012-10-17", "Statement": [
      {"Effect": "Allow", "Action": "dynamodb:PutItem", "Resource": "PASTE_TABLE_ARN"}]}

5. EC2 > your instance > Actions > Security > Modify IAM role > `angel-trader-ec2`.

## 9. Run it all the time
    sudo nano /etc/systemd/system/angel.service

    [Unit]
    Description=Angel trading dashboard
    After=network-online.target
    Wants=network-online.target

    [Service]
    User=ubuntu
    WorkingDirectory=/home/ubuntu/angel_dashboard
    Environment=STREAMLIT_SERVER_ADDRESS=127.0.0.1
    Environment=STREAMLIT_SERVER_HEADLESS=true
    ExecStart=/home/ubuntu/angel_dashboard/.venv/bin/python run.py
    Restart=always
    RestartSec=10

    [Install]
    WantedBy=multi-user.target

(Remove the leading spaces when pasting.) Then:

    sudo systemctl daemon-reload
    sudo systemctl enable --now angel
    journalctl -u angel -f        # live logs; Ctrl+C to leave

## 10. HTTPS
    sudo nano /etc/caddy/Caddyfile

Replace everything with:

    trade.yourdomain.com {
        reverse_proxy 127.0.0.1:8501
    }

    sudo systemctl reload caddy

## 11. Check before real money
- [ ] A private browser window shows only "Sign in with Google".
- [ ] A different Google account is refused.
- [ ] `http://YOUR_IP:8501` does not open.
- [ ] Next market morning: heartbeat in logs, 9:20 count, 50 DMA count.
- [ ] After a trade: items appear in DynamoDB > Explore items.
- [ ] Reboot the server (`sudo reboot`): the app comes back by itself.
- [ ] Then set `LIVE_ORDERS=yes`, `sudo systemctl restart angel`, and test **one share**.

## Old records, updates, backups
- Copy old records from Windows (user folder) to the server:
  `scp -i key.pem angel_*.json ubuntu@YOUR_IP:~/data/`
- Update the app only outside market hours, keeping `.env` and `secrets.toml`, then restart.
- Files such as `settings.json` and `entries_*.json` live in the project folder; keep them when updating.
- DynamoDB is a copy of trades and entry details only. Also take an EC2 volume snapshot now and then.
- If your home IP changes and SSH fails, update the port 22 rule to "My IP".
- The free plan ends after 6 months or when credits run out: upgrade or move before then.
