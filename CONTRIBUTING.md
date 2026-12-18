# Contributing to Aedn Analytics

Thank you for helping. Bug reports, report ideas and fixes are all welcome.

## Report a bug or ask for a report

Use **[Issues](https://github.com/Aedn-Technologies/aedn-analytics/issues/new/choose)** and pick the form that fits.
Please **never include guest names, passwords, or figures you are not allowed to share**. The Control Panel's
*Collect OPERA info for support* and the setup wizard's *support bundle* produce files without passwords or guest
data; attach those instead.

## Change the code

1. Fork the repository and create a branch.
2. Keep OPERA read-only: the program may only read from OPERA. Any change that writes to OPERA is refused.
3. No guest names in the warehouse: lists with names are read live from OPERA.
4. Run the test before opening a pull request:
   `python tests/fresh_install_test.py --pg-bin <PostgreSQL 16 bin folder>`
   It builds a throw-away warehouse against a fake OPERA and checks every report's SQL. GitHub runs it again on
   every pull request.
5. Update `docs/RELEASE_NOTES.txt` and, if users see the change, `docs/manual.html` or `docs/admin_guide.html`.

By contributing you agree that your contribution is licensed under the GNU AGPL-3.0, like the rest of the project.

## Questions

Email [hello@aedntech.com](mailto:hello@aedntech.com).
