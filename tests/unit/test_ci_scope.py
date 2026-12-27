from scripts.ci_scope import compute_scope, main


def scope(*paths):
    return compute_scope(list(paths))


def test_docs_only():
    s = scope('docs/guide.md', 'README.md', 'LICENSE')
    assert s['python_full'] is False
    assert s['python_repo_text'] is True
    assert s['frontend'] is False and s['browser'] is False
    assert s['dashboard'] is False and s['ruff'] is False


def test_frontend_only():
    s = scope('frontend/src/App.tsx')
    assert s['python_full'] is False and s['python_repo_text'] is True
    assert s['frontend'] is True and s['browser'] is True
    assert s['dashboard'] is False and s['ruff'] is False


def test_design_guide_counts_as_frontend_not_docs():
    s = scope('design-guide/UI-CONTRACT.md')
    assert s['frontend'] is True and s['python_full'] is False


def test_dashboard_only():
    s = scope('admin-dashboard/app.py')
    assert s['dashboard'] is True and s['ruff'] is True
    assert s['python_full'] is False and s['python_repo_text'] is True
    assert s['frontend'] is False


def test_src_change_runs_python_not_frontend():
    s = scope('src/main_app/processing.py')
    assert s['python_full'] is True and s['python_repo_text'] is False
    assert s['ruff'] is True and s['frontend'] is False


def test_tests_change_is_backend():
    assert scope('tests/unit/test_x.py')['python_full'] is True


def test_openapi_is_backend_and_frontend():
    s = scope('openapi.yaml')
    assert s['python_full'] is True and s['frontend'] is True and s['browser'] is True


def test_workflow_change_runs_everything():
    s = scope('.github/workflows/ci.yml')
    assert s['python_full'] and s['frontend'] and s['browser'] and s['dashboard'] and s['ruff']
    assert s['python_repo_text'] is False


def test_unknown_top_level_file_is_backend():
    assert scope('mystery.cfg')['python_full'] is True


def test_mixed_docs_and_frontend():
    s = scope('docs/a.md', 'frontend/src/a.ts')
    assert s['python_full'] is False and s['python_repo_text'] is True and s['frontend'] is True


def test_docs_named_directory_under_src_is_backend():
    assert scope('src/docs/render.py')['python_full'] is True


def test_markdown_under_src_is_docs():
    s = scope('src/notes/README.md')
    assert s['python_full'] is False and s['python_repo_text'] is True


def test_empty_input_runs_everything():
    assert all(compute_scope([]).values())


def test_force_all():
    assert all(compute_scope(['docs/a.md'], force_all=True).values())


def test_main_all_flag_prints_every_key(capsys):
    main(['--all'])
    lines = capsys.readouterr().out.splitlines()
    assert 'python_full=true' in lines and 'python_repo_text=true' in lines
    assert all(line.endswith('=true') for line in lines)


def test_main_accepts_paths_as_arguments(capsys):
    main(['docs/a.md'])
    assert 'python_full=false' in capsys.readouterr().out.splitlines()
