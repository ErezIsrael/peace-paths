#!/bin/bash
# Stop the Peace Paths update timers (disables auto-start, stops current runs)
echo 'Stopping Peace Paths update timers...'
systemctl --user stop peace-paths-fast.service 2>/dev/null
systemctl --user stop peace-paths-daily.service 2>/dev/null
systemctl --user disable peace-paths-fast.timer
systemctl --user disable peace-paths-daily.timer
echo ''
echo 'Timers status:'
systemctl --user list-timers --all | grep -E '(peace|NEXT)' || echo '(none active)'
echo ''
echo 'To restart: ~/peace-paths/start-updates.sh'
