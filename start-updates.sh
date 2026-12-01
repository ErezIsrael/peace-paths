#!/bin/bash
# Start the Peace Paths update timers (fast every 2 h by day, daily at 02:00)
echo 'Starting Peace Paths update timers...'
systemctl --user daemon-reload
systemctl --user enable --now peace-paths-fast.timer
systemctl --user enable --now peace-paths-daily.timer
echo ''
echo 'Timers active:'
systemctl --user list-timers --all | grep -E '(peace|NEXT)'
echo ''
echo 'Logs: journalctl --user -u peace-paths-fast.service'
