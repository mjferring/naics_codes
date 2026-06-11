#!/bin/bash
# Sync local database and web files to mattferring.com
# Usage: ./sync-to-server.sh

set -e

REMOTE_USER="u675575368"
REMOTE_HOST="157.173.209.21"
REMOTE_PORT="65002"
REMOTE_WEB="~/domains/mattferring.com/public_html"
REMOTE_DATA="~/domains/mattferring.com/data"
SSH_OPTS="-p $REMOTE_PORT -o StrictHostKeyChecking=no"

echo "==> Creating data directory on server (if needed)..."
ssh $SSH_OPTS "$REMOTE_USER@$REMOTE_HOST" "mkdir -p ~/domains/mattferring.com/data"

echo "==> Syncing database..."
rsync -av --progress -e "ssh $SSH_OPTS" \
  data/business_intel.sqlite3 \
  "$REMOTE_USER@$REMOTE_HOST:$REMOTE_DATA/business_intel.sqlite3"

echo "==> Syncing web files..."
rsync -av --progress -e "ssh $SSH_OPTS" \
  --exclude='*.pyc' \
  web/ \
  "$REMOTE_USER@$REMOTE_HOST:$REMOTE_WEB/"

echo ""
echo "Done. Site live at https://mattferring.com"
