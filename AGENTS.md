# Working in this code

This is a fork of Odysseus. Work goes into the branch `custom`.

- Run only the tests that belong to your change, such as `python3 -m pytest -q tests/test_project_commands.py`. All tests
  together take more than ten minutes, and some of them cannot work in the closed off place of a thread. GitHub runs them all.
  Never remove or weaken a test.
- `ruff` and `mypy` are not used here and not installed. Keep to the style of the file you change.
- A file that the program runs needs its own line in `docker-compose.override.yml`, `tests/test_compose_mounts.py` checks that.
- When your change can be seen, look at it in the real page. This starts your copy with sample data and a test user, and
  writes a screenshot:

      python3 scripts/demo_app.py screen.png --click "#tool-projects-btn" --click "text=Sample project"

  `python3 scripts/demo_app.py --help` tells about the other steps. What your change needs and is not in the sample data, add
  in `add_sample_data`. Look at the picture yourself with `look_at_picture` when you have that tool, and repair what is
  not right. Then show it with `show_file` and remove the file after that.
  The tool `check_page` is not for this code: the page of Odysseus needs a test user and sample data, and only this
  script gives them.
