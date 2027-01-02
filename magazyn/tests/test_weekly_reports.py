import magazyn.services.print_agent_runtime as print_agent_runtime
from magazyn.services import label_agent_loop


def test_weekly_report_not_sent_when_disabled(monkeypatch):
    agent = print_agent_runtime.agent
    agent.config = agent.config.with_updates(
        enable_weekly_reports=False,
        enable_monthly_reports=False,
    )
    calls = []
    monkeypatch.setattr(label_agent_loop, "send_report", lambda *a, **k: calls.append(a))
    label_agent_loop.report_service(agent).send_periodic_reports()
    assert calls == []
