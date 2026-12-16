#!/usr/bin/env bash
set -e

INSTALL_DIR="$HOME/100xprism"
LEGACY_DIR="$HOME/100x-dev"

# Migrate a legacy 100x-dev clone to the new name before anything else (rebrand).
if [ -d "$LEGACY_DIR/.git" ] && [ ! -d "$INSTALL_DIR" ]; then
  echo "Migrating ~/100x-dev → ~/100xprism (rebrand)..."
  mv "$LEGACY_DIR" "$INSTALL_DIR"
  git -C "$INSTALL_DIR" remote set-url origin https://github.com/rajitsaha/100xprism.git 2>/dev/null || true
fi

if [ -d "$INSTALL_DIR/.git" ]; then
  echo "100xprism already installed — pulling latest..."
  # Local edits make the pull refuse; set them aside in a named stash (nothing is lost).
  if [ -n "$(git -C "$INSTALL_DIR" status --porcelain --untracked-files=all)" ]; then
    git -C "$INSTALL_DIR" stash push --include-untracked -m "100xprism auto-stash before update $(date -u +%Y-%m-%dT%H:%M:%SZ)" --quiet \
      || { echo "Error: $INSTALL_DIR has local changes that could not be stashed."; exit 1; }
    echo "Local changes in $INSTALL_DIR were saved to a git stash. Restore them with: git -C \"$INSTALL_DIR\" stash pop"
  fi
  git -C "$INSTALL_DIR" pull --rebase origin main --quiet \
    || { echo "Error: git pull failed. Check your network or resolve any conflicts in $INSTALL_DIR."; exit 1; }
else
  echo "Installing 100xprism..."
  git clone https://github.com/rajitsaha/100xprism.git "$INSTALL_DIR" --quiet \
    || { echo "Error: git clone failed. Check your network and try again."; exit 1; }
fi

exec bash "$INSTALL_DIR/install.sh" "$@"
