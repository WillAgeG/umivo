"""Inline approvals in the real web view, with no commands or model requests."""
from browser_ui import click, review_screenshots
from test_web_daily import hold_requests
from test_web_timeline import page  # noqa: F401 — pytest fixture


def open_card(page, kind):
    page.eval("view.session = 'review-fixture'; setState({ id: view.session, title: 'Review', "
              "model: 'gpt-6.2-sol', plan_mode: " + ("true" if kind == 'plan' else "false") + " }); "
              "log.replaceChildren(); window.umivoLanguage('ru');")
    hold_requests(page, "path.startsWith('/api/sessions/review-fixture/approve')")
    if kind == 'plan':
        page.eval("show({type:'assistant',text:'1. Обновить стили.\\n2. Проверить темы.'}); renderPlanApproveCard()")
        return '.plan-approve-card'
    page.eval("renderApprovalCard({id:'request-1', command:'npm install', cwd:'/example/project', "
              "categories:['network','write'], reasons:['Network','Files']})")
    return '.approval-card'


def test_command_approval_reports_failure_locally_and_uses_exact_decision(page):
    card = open_card(page, 'command')
    assert page.eval(f"document.querySelector('{card} .approval-cmd').textContent") == 'npm install'
    page.wait_for("document.querySelector('.approval-copy').title === 'Скопировать команду'")
    assert page.eval("document.querySelector('.approval-cwd').textContent") == '/example/project'
    click(page, f'{card} .btn.ink')
    assert page.eval("held[0].body") == {'id': 'request-1', 'decision': 'allow_once'}
    assert page.eval("document.querySelector('.approval-card').getAttribute('aria-busy')") == 'true'
    assert page.eval("[...document.querySelectorAll('.approval-actions button')].every(b=>b.disabled)")
    page.eval("held[0].reject(new Error('Не удалось связаться с сервисом'))")
    page.wait_for("document.querySelector('.approval-feedback.is-error')?.textContent.includes('с сервисом')")
    assert page.eval("$('notice').hidden && !document.querySelector('.approval-actions .ink').disabled")
    click(page, f'{card} .approval-quiet')
    assert page.eval("held[1].body.decision") == 'deny'
    page.eval("held[1].resolve({decision:'deny'})")
    page.wait_for("Boolean(document.querySelector('.approval-card.is-settled details'))")
    assert page.eval("document.querySelector('.approval-settled').textContent") == 'Команда отклонена'
    assert not page.eval("Boolean(document.querySelector('.approval-actions'))")
    click(page, f'{card} summary')
    assert page.eval("document.querySelector('.approval-details').open")


def test_refine_keeps_draft_and_read_only_then_plan_can_be_started_once(page):
    card = open_card(page, 'plan')
    page.eval("setInput('Проверить ещё один сценарий')")
    click(page, f'{card} .approval-actions button:last-child')
    assert page.eval("document.activeElement === input && view.state.plan_mode && held.length === 0")
    assert page.eval("input.value") == 'Проверить ещё один сценарий'
    page.wait_for("document.querySelector('.approval-feedback').textContent.includes('чтения')")
    click(page, f'{card} .plan-start')
    page.eval("document.querySelector('.plan-start').click()")
    assert page.eval("held.map(x=>x.path)") == ['/api/sessions/review-fixture/approve-plan']
    page.eval("held[0].resolve({result:'started', state:{...view.state,plan_mode:false,busy:true}})")
    page.wait_for("Boolean(document.querySelector('.plan-approve-card.is-settled')) && !view.state.plan_mode")
    assert page.eval("input.value") == 'Проверить ещё один сценарий'
    assert page.eval("document.querySelector('.approval-settled').textContent") == 'План утверждён · выполнение началось'


def test_late_plan_response_does_not_change_a_new_conversation(page):
    open_card(page, 'plan')
    click(page, '.plan-start')
    page.eval("const beforeReview = view.state; clearSession(); setInput('Другой диалог'); "
              "held[0].resolve({result:'started',state:{...beforeReview,plan_mode:false,busy:true}})")
    page.wait_for("input.value === 'Другой диалог' && !view.session")
    assert page.eval("view.state === null && $('notice').hidden")
    assert not page.eval("Boolean(log.querySelector('.plan-approve-card'))")


def test_approvals_fit_narrow_windows_and_both_themes(page):
    first = open_card(page, 'command')
    page.eval("renderApprovalCard({id:'long', command:'npm '+('a'.repeat(100)), "
              "cwd:'/example/'+('nested/'.repeat(15)), reasons:['Доступ к сети', 'Изменение файлов']}); "
              "setState({...view.state,plan_mode:true}); renderPlanApproveCard()")
    for width in (1280, 390, 320):
        page.set_viewport(width, 740)
        for theme in ('dark', 'light'):
            page.eval(f"applyTheme('{theme}')")
            assert page.eval("[...document.querySelectorAll('.approval-card,.plan-approve-card')].every(c=>"
                             "{const r=c.getBoundingClientRect(); return r.left>=0 && r.right<=innerWidth && "
                             "c.scrollWidth<=c.clientWidth && [...c.querySelectorAll('.approval-actions button')]"
                             ".every(b=>b.clientWidth>=b.scrollWidth);})")
        if width in (1280, 390):
            review_screenshots(page, f'approval-cards-{width}')
    assert page.eval(f"Boolean(document.querySelector('{first} .approval-copy'))")
