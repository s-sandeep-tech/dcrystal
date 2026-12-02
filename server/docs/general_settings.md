# General Settings

`/settings?tab=general` lets each authenticated user save Appearance (system/light/dark), Table density (comfortable/compact), Landing page (Dashboard or an authorized report), and Default Zoom (75/90/100/110/125/150 percent). Save and Reset use AJAX. Theme changes preview immediately; leaving the tab discards an unsaved theme preview.

Preferences are stored by internal `users.id` in `user_general_preferences`; clients cannot supply an owner. Defaults are system, comfortable, Dashboard, and 100%. Reset deletes only the current user's row. No preferences are stored in shared browser storage. Each server-rendered page receives the current account's saved preferences. System appearance follows OS changes while the page is open. Compact density changes report table row padding. Zoom applies to reports with existing zoom controls; manual adjustments last for the current visit, and reset controls continue to mean 100%.

Login returns a validated landing page; password-reset redirects take priority. The landing-page list uses the existing accessible-report catalog. If report access is removed, Dashboard becomes the effective landing page. Export formatting and report data/aging calculations are unchanged.

## Deployment

Apply `server/scripts/create_user_general_preferences.sql` to the application PostgreSQL database before deploying/restarting updated workers. The table is additive, requires no seed rows, and preserves existing users and settings. The local development table has been created.

## Verification

Run `python -m unittest discover -s tests -p test_general_preferences.py` from `server`. Tests cover authentication, defaults, persistence, account isolation, validation, reset, forbidden/stale landing pages, login behavior, and forced-password-reset priority.
