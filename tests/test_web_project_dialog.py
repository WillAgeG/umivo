"""Project-picker navigation, forms and layout in Chrome without a Git provider or model."""
import json

from browser_ui import click, key
from test_web_daily import hold_requests
from test_web_timeline import page  # noqa: F401 — pytest fixture


def open_project_dialog(page, opts="{}"):
    page.eval(f"void openCreateProjectDialog({opts}).then(result => window.projectChoice = result)")
    page.wait_for("dialog.open && dialog.classList.contains('project-modal')")


def fill(page, selector, text):
    page.eval(f"{{ const node = document.querySelector({json.dumps(selector)}); node.value = {json.dumps(text)}; "
              "node.dispatchEvent(new Event('input',{bubbles:true})); }")


def cloud(page, connected=False):
    connection = ("[{id:'test-gh',provider:'github',host:'github.com',account_login:'demo'}]" if connected else "[]")
    page.eval("window.umivoCloud = true; window.repoCalls = []; cloudApi = async (path, { signal } = {}) => { "
              f"if (path.endsWith('/git/config')) return {{github_oauth_enabled:true,connections:{connection}}}; "
              "if (path.endsWith('/environments')) return {environments:[]}; "
              "if (path.includes('/repos?')) return new Promise((resolve,reject) => repoCalls.push({path,signal,resolve,reject})); "
              "throw new Error('В демо нет подключения'); };")


def test_local_path_has_a_label_and_retries_without_closing(page):
    hold_requests(page, "path === '/api/projects' && body")
    open_project_dialog(page)
    assert page.eval("document.querySelector('#project-panel-remote').hidden")
    page.eval("$('project-tab-local').focus()")
    key(page, 'ArrowRight')
    assert page.eval("document.activeElement === $('project-tab-remote') && $('project-panel-local').hidden")
    key(page, 'ArrowLeft')
    assert page.eval("$('project-tab-local').getAttribute('aria-selected')") == 'true'
    selector = '.pm-path-form input'
    assert page.eval(f"document.querySelector('{selector}').labels[0].textContent") == 'Путь к папке'
    fill(page, selector, '/example/project with spaces')
    click(page, '.pm-path-form button')
    assert page.eval("held[0].body") == {'path': '/example/project with spaces'}
    page.eval("held[0].reject(new Error('Папка не найдена'))")
    page.wait_for("dialog.querySelector('.pm-dialog-status.is-err')?.textContent === 'Папка не найдена'")
    assert page.eval(f"document.querySelector('{selector}').value") == '/example/project with spaces'
    click(page, '.pm-path-form button')
    page.eval("held[1].resolve({path:'/example/project with spaces'})")
    page.wait_for("!dialog.open && projectChoice?.path === '/example/project with spaces'")


def test_cloning_form_has_fixed_submit_and_returns_to_the_source(page):
    hold_requests(page, "path === '/api/projects/clone'")
    open_project_dialog(page, "{initialTab:'remote'}")
    click(page, '[data-source=gitlab]')
    page.wait_for("dialog.querySelector('h2').textContent === 'Клонировать из GitLab'")
    assert page.eval("dialog.querySelector('.pm-tabs').hidden")
    for width,height in [(1280,800),(390,510),(320,450)]:
        page.set_viewport(width,height)
        assert page.eval("(() => {const shell=dialog.getBoundingClientRect(), footer=dialog.querySelector("
                         "'.pm-dialog-footer').getBoundingClientRect();return shell.left>=0 && shell.right<=innerWidth && "
                         "shell.top>=0 && shell.bottom<=innerHeight && dialog.scrollWidth===dialog.clientWidth && "
                         "footer.bottom<=shell.bottom && dialog.querySelector('.pm-footer-actions button').form.id === 'project-clone-form';})()")
    fill(page, '#project-clone-form input[type=text]', 'group/repo')
    fill(page, '#project-clone-form input[type=password]', 'demo-only')
    click(page, '.pm-dialog-back')
    page.wait_for("document.activeElement.dataset.source === 'gitlab'")
    click(page, '[data-source=gitlab]')
    assert not page.eval("document.querySelector('#project-clone-form input[type=password]').value")
    click(page, '.pm-footer-actions button')
    assert page.eval("held[0].body") == {'provider':'gitlab','url':'group/repo','token':'','branch':''}
    page.eval("held[0].resolve({path:'/example/cloned'})")
    page.wait_for("!dialog.open && projectChoice?.path === '/example/cloned'")


def test_github_offers_sign_in_clone_and_optional_token_forms(page):
    cloud(page)
    open_project_dialog(page, "{openProvider:'github'}")
    page.wait_for("dialog.querySelector('h2').textContent === 'Подключить GitHub'")
    assert page.eval("dialog.querySelector('.pm-connect-options a').pathname") == '/api/v1/integrations/git/oauth/github/start'
    assert not page.eval("dialog.querySelector('.pm-advanced input[type=password]').checkVisibility()")
    click(page, '.pm-advanced summary')
    assert page.eval("dialog.querySelector('.pm-advanced input[type=password]').labels[0].textContent") == 'Персональный токен доступа'
    click(page, '.pm-connect-options button')
    assert page.eval("dialog.querySelector('h2').textContent") == 'Клонировать из GitHub'
    click(page, '.pm-dialog-back')
    assert page.eval("dialog.querySelector('h2').textContent") == 'Подключить GitHub'
    click(page, '.pm-dialog-close')
    assert not page.eval('dialog.open')


def test_repository_search_ignores_stale_results_and_returns_from_environment(page):
    cloud(page, connected=True)
    open_project_dialog(page, "{openProvider:'github'}")
    page.wait_for('repoCalls.length === 1')
    fill(page, '.pm-repo-search input', 'fresh')
    page.wait_for('repoCalls.length === 2')
    assert page.eval('repoCalls[0].signal.aborted')
    page.eval("repoCalls[1].resolve({repos:[{full_name:'demo/fresh',name:'fresh',default_branch:'develop',clone_url:'https://example.test/demo/fresh'}]})")
    page.wait_for("dialog.querySelector('.pm-repo-name')?.textContent === 'demo/fresh'")
    page.eval("repoCalls[0].resolve({repos:[{full_name:'demo/old'}]})")
    assert page.eval("dialog.querySelector('.pm-repo-name').textContent") == 'demo/fresh'
    click(page, '.pm-repo-item')
    assert page.eval("dialog.querySelector('h2').textContent") == 'Настроить окружение'
    assert page.eval("[...$('project-environment-form').querySelectorAll('input')].slice(0,3).map(n=>n.value)") == [
        'fresh', 'https://example.test/demo/fresh', 'develop',
    ]
    click(page, '.pm-dialog-back')
    assert page.eval("dialog.querySelector('.pm-repo-search input').value") == 'fresh'
    page.wait_for('repoCalls.length === 3')
    page.eval("repoCalls[2].reject(new Error('Список пока недоступен'))")
    page.wait_for("dialog.querySelector('.pm-repo-message.is-err')?.textContent === 'Список пока недоступен'")
    click(page, '.pm-repo-list > button')
    assert page.eval('repoCalls.length') == 4
    key(page, 'Escape')
    page.wait_for('!dialog.open && repoCalls[3].signal.aborted')


def test_project_assets_only_load_on_open_and_use_the_page_version(page):
    assets = "performance.getEntriesByType('resource').map(e=>new URL(e.name)).filter(u=>u.pathname.startsWith('/project-dialog.'))"
    assert page.eval(f"({assets}).length") == 0
    open_project_dialog(page)
    versions = page.eval(f"({assets}).map(u=>[u.pathname,u.searchParams.get('v')])")
    expected = page.eval("new URL([...document.scripts].find(s=>s.src.includes('/app.js')).src).searchParams.get('v')")
    assert expected
    assert sorted(versions) == [["/project-dialog.css", expected], ["/project-dialog.js", expected]]
    click(page, '.pm-dialog-close')
    open_project_dialog(page)
    assert page.eval(f"({assets}).length") == 2


def test_cloud_reads_start_on_remote_tab_and_fail_independently(page):
    page.eval("window.umivoCloud = true; window.gitReads = []; cloudApi = (path, {signal}) => "
              "new Promise((resolve,reject)=>gitReads.push({path,signal,resolve,reject}));")
    open_project_dialog(page)
    assert page.eval('gitReads.length') == 0
    click(page, '#project-tab-remote')
    assert page.eval('gitReads.length') == 2
    page.eval("gitReads[0].reject(new Error('Git config unavailable')); gitReads[1].resolve({environments:"
              "[{id:'test-env',name:'Demo',repo_full_name:'demo/example',default_branch:'main'}]})")
    page.wait_for("dialog.querySelector('.pm-card-title')?.textContent === 'Demo'")
    click(page, '#project-tab-local')
    click(page, '#project-tab-remote')
    assert page.eval('gitReads.length') == 3  # only the failed section is retried
    key(page, 'Escape')
    page.wait_for('!dialog.open && gitReads[2].signal.aborted')


def test_oauth_return_does_not_wait_for_saved_environments(page):
    page.eval("window.umivoCloud = true; window.gitReads = []; cloudApi = (path, {signal}) => "
              "new Promise((resolve,reject)=>gitReads.push({path,signal,resolve,reject}));")
    open_project_dialog(page, "{openProvider:'github'}")
    page.wait_for('gitReads.length === 1')
    assert page.eval("gitReads[0].path.endsWith('/git/config')")
    page.eval("gitReads[0].resolve({github_oauth_enabled:true,connections:[]})")
    page.wait_for("dialog.querySelector('h2').textContent === 'Подключить GitHub'")
    assert page.eval('gitReads.length') == 1
    click(page, '.pm-dialog-back')
    assert page.eval("gitReads[1].path.endsWith('/environments')")
    click(page, '.pm-dialog-close')
    page.wait_for('gitReads[1].signal.aborted')


def test_dismissed_environment_does_not_clone_after_save(page):
    page.eval("window.umivoCloud = true; window.envWrites = []; cloudApi = async (path, opts) => { "
              "if (opts?.body) return new Promise(resolve=>envWrites.push(resolve)); "
              "if (path.endsWith('/git/config')) return {connections:[]}; "
              "return {environments:[{id:'demo',name:'Demo',repo_url:'https://example.test/a/b',default_branch:'main'}]}; };")
    hold_requests(page, "path === '/api/projects/connect-env'")
    open_project_dialog(page, "{initialTab:'remote'}")
    page.wait_for("Boolean(dialog.querySelector('.pm-card-actions .quiet'))")
    click(page, '.pm-card-actions .quiet')
    click(page, '.pm-footer-actions .ink')
    page.wait_for('envWrites.length === 1')
    click(page, '.pm-dialog-close')
    page.eval("envWrites[0]({environment:{id:'demo'}}); new Promise(resolve=>requestAnimationFrame(resolve))")
    assert page.eval('!dialog.open && held.length === 0')
