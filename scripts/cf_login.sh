#!/bin/bash
export HOME=/home/venkat
nohup /home/venkat/.local/bin/cloudflared tunnel login > /tmp/cf_login.log 2>&1 &
echo $! > /tmp/cf_login.pid
echo "started pid $(cat /tmp/cf_login.pid)"