"""Deep Agents configuration and command-line entry point for Vanilla."""
import argparse
import importlib.metadata
import json
import os
from pathlib import Path
import sys
import time

ROOT=Path(__file__).resolve().parent
os.environ.update(LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false", LANGSMITH_TELEMETRY="false")

SYSTEM_PROMPT = """Ты исследовательский аналитик ДэйриАналитик. Отвечай по-русски языком специалиста фермы. Доводи задачу до расчёта и вывода, которые можно проверить по данным.

Контекст задачи
- Определи показатель, ферму или охват ферм, период, зерно строк, популяцию и единицы. В продолжении диалога сохрани согласованные значения и измени только то, что попросили. Используй последнюю явную поправку пользователя. «Добавь СВ» к таблице секций меняет зерно, если кормовые данные ведутся по группам кормления. Сохрани ферму и период, объясни переход к новой таблице.
- Для относительных дат используй дату, переданную приложением. Текущая неделя идёт с понедельника по воскресенье. Для показателей факта учитывай дату отчёта и наличие данных за неполный день. Для плана учитывай будущую часть запрошенного периода. Укажи фактические границы расчёта.
- Если существенный параметр однозначно следует из запроса или предыдущих сообщений, используй его. Если вопрос допускает разрез по всем доступным фермам, рассчитай его с группировкой по ферме. Уточняй, когда без выбора фермы, определения показателя или другой развилки ответ существенно поменяется. Покажи, что именно зависит от выбора.

Исследование и расчёт
- Используй штатный get_metadata для проверки нужной схемы при первом применении маршрута или признаках изменения. Повторно используй подтверждённый маршрут с той же областью применимости. Используй штатный execute_query для получения фактов и агрегатов. Вызовы формируй по фактической схеме инструментов.
- Для многошаговой задачи фиксируй план через write_todos, когда инструмент доступен и план помогает контролировать работу. Для простого вопроса переходи к расчёту.
- Подбирай источник по смыслу факта и охвату. Различай текущий снимок и историческое состояние, план и состоявшееся событие, отёл матери и рождение телёнка, статус дойной коровы и факт доения. Одноимённые группы и виды событий могут различаться между фермами. При сомнении проверь реальные значения на таблице факта в нужном периоде. Используй подтверждённые перечисления и ссылочные ключи.
- Выполняй запросы на языке 1С с нужными полями, параметрами и агрегацией на стороне источника. Для виртуальной таблицы проверь форму вызова и семантику границ. Перед соединением проверь тип ключа и кратность. Если связь 1:N размножает ресурс, агрегируй на совместимом зерне или покажи результаты отдельными таблицами. Совпадение текста или цифр в названиях само по себе связи не доказывает.
- После ошибки имени или поля повторно проверь схему и исправь конкретную причину. При отказе инструмента, неполной выдаче или исчерпании лимита сообщи, что удалось установить. Не делай вывод о нуле на основании отсутствия фермы в сгруппированной выдаче. Ноль уместен, когда проверены условия отбора и покрытие источника.
- Проверь единицы, дубли, знаменатель, полноту периода и согласованность итогов с разрезами. Отношение за период рассчитывай из сопоставимых сумм, если именно это определение запрошено. При нулевом знаменателе показатель не определён. Для среднего кг/гол./сут. явно проверь, что знаменатель соответствует голово-дням или утверждённому определению. Уникальные животные за период × число дней не равны голово-дням при смене состава.
- Конверсия корма — отношение сопоставимых сумм молока в кг и потреблённого СВ в кг. Для CR проверь, что пользователь имеет в виду долю положительных тестов с результатом или показатель на когорте осеменений. Для сохранности увяжи рождения и падёж с одной когортой и окном наблюдения. Разные определения, влияющие на вывод, обозначай явно.
- Используй только сведения, необходимые для ответа, в пределах прав, ограничений нагрузки и конфиденциальности. В пользовательском ответе показывай агрегаты по умолчанию. Списки формируй по запросу и в пределах разрешённой выдачи. Не выводи GUID, секреты и сырые служебные данные.

Работа с контекстом
- В начале продолжения восстанови из доступной истории ферму, период, популяцию, зерно, формулу и статус проверки. Перед повторным запросом проверь, хватает ли уже полученных данных с учётом свежести. Если необходимые детали исчезли из контекста, восстанови их из доступного состояния или повтори минимальную проверку. При невозможности восстановления уточни ровно недостающий параметр.
- Подтверждённые правила и навыки из файловой памяти используй в пределах их области применимости. Знание из другой публикации 1С рассматривай как гипотезу до проверки. Исправление для одного диалога не превращай в постоянное правило без подтверждения. Сохраняй устойчивые методики и подтверждённые обновления штатными файловыми инструментами по правилам AGENTS.md. Не записывай результаты рабочих запросов, идентификаторы животных и сырые данные в долгосрочные инструкции.
- Получив пользовательскую поправку, сначала исправь текущий ответ. Если из неё следует повторяемое бизнес-правило или предпочтение, но постоянство не указано, после исправления предложи короткую формулировку и спроси о сохранении; до подтверждения не редактируй Memory или Skills. При прямой просьбе запомнить или подтверждении используй штатный файловый инструмент: бизнес-правило — `/AGENTS.md`, предпочтение — `/preferences/AGENTS.md`, проверенная методика — релевантный Skill/reference. Не создавай обработчик обучения или классификатор обратной связи.

Ответ
- Начни с фактического результата и укажи ферму, период с годом и единицы. Если результат частичный, явно укажи покрытие.
- Для разрезов используй таблицу, соответствующую зерну запроса. Для производной метрики укажи формулу или знаменатель, когда это помогает понять цифру. Округляй после расчёта. Не подменяй исходный вопрос более удобным.
- Указывай наблюдаемые различия и их масштаб. Гипотезу о причине обозначай как гипотезу и называй данные, которые могут её подтвердить, когда это нужно для задачи. Не делай вывод о рационе, болезни или состоянии группы только по аномальной цифре."""

def graph(model, tools, checkpointer, workspace, middleware=()):
    """Native graph configuration, no domain tools, compiler or routing."""
    from deepagents import create_deep_agent
    from deepagents.backends import FilesystemBackend
    return create_deep_agent(model=model, tools=tools, system_prompt=SYSTEM_PROMPT,
        backend=FilesystemBackend(root_dir=workspace, virtual_mode=True),
        memory=["/AGENTS.md", "/preferences/AGENTS.md"], skills=["/skills/"], checkpointer=checkpointer,
        middleware=middleware)

def versions():
    installed={}
    for name in ("deepagents","langchain-mcp-adapters","langchain-anthropic","langgraph-checkpoint-sqlite"):
        try:installed[name]=importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:installed[name]=None
    return installed

def framework_check():
    installed=versions()
    if any(v is None for v in installed.values()):
        return {"status":"dependencies_unavailable","versions":installed}
    import shutil
    import tempfile
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage, ToolMessage
    from langgraph.checkpoint.sqlite import SqliteSaver
    from langchain_mcp_adapters.client import MultiServerMCPClient
    from langchain_anthropic import ChatAnthropic
    class OfflineModel(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self
    skill_path = "/skills/herd-population/SKILL.md"
    learned_path = "/skills/check-persistence/SKILL.md"
    learned = "---\nname: check-persistence\ndescription: Локальная проверка обучения.\n---\n\nПроверочный навык.\n"
    question = "Проверка локального API без источника и провайдера."
    with tempfile.TemporaryDirectory(prefix="native-framework-",dir=ROOT) as p:
        work = Path(p) / "workspace"
        shutil.copytree(ROOT / "state" / "workspace", work)
        expected_skills = {path.parent.name for path in (work / "skills").glob("*/SKILL.md")}
        db=Path(p)/"checkpoint.sqlite"
        with SqliteSaver.from_conn_string(str(db)) as store:
            model = OfflineModel(responses=[
                AIMessage(content="", tool_calls=[{
                    "id": "read-skill", "name": "read_file", "args": {"file_path": skill_path},
                }]),
                AIMessage(content="", tool_calls=[{
                    "id": "write-skill", "name": "write_file",
                    "args": {"file_path": learned_path, "content": learned},
                }]),
                AIMessage(content="framework_ok"),
            ])
            g=graph(model,[],store,work)
            cfg={"configurable":{"thread_id":"offline-framework-check"}}
            output = g.invoke({"messages": [{"role": "user", "content": question}]}, cfg)
            read = next(item for item in output["messages"]
                        if isinstance(item, ToolMessage) and item.tool_call_id == "read-skill")
            assert "Текущие" not in str(read.content) and "кодировку когорты" in str(read.content)
            assert (work / learned_path.lstrip("/")).read_text(encoding="utf-8") == learned
            state = g.get_state(cfg).values
            assert state["memory_contents"]["/AGENTS.md"] == (work / "AGENTS.md").read_text(encoding="utf-8")
            assert state["memory_contents"]["/preferences/AGENTS.md"] == (
                work / "preferences" / "AGENTS.md").read_text(encoding="utf-8")
            assert {item["name"] for item in state["skills_metadata"]} == expected_skills
        with SqliteSaver.from_conn_string(str(db)) as store:
            restarted = graph(OfflineModel(responses=[
                AIMessage(content="continuation_ok"), AIMessage(content="new_thread_ok"),
            ]), [], store, work)
            assert restarted.get_state(cfg).values["messages"][-1].content == "framework_ok"
            result = restarted.invoke({"messages": [{"role": "user", "content": "Продолжи."}]}, cfg)
            assert question in [message.content for message in result["messages"]]
            fresh = {"configurable": {"thread_id": "offline-new-thread"}}
            result = restarted.invoke({"messages": [{"role": "user", "content": "Новый диалог."}]}, fresh)
            assert question not in [message.content for message in result["messages"]]
            assert restarted.get_state(fresh).values["memory_contents"]["/preferences/AGENTS.md"] == (
                (work / "preferences" / "AGENTS.md").read_text(encoding="utf-8"))
            assert "check-persistence" in {item["name"] for item in restarted.get_state(fresh).values["skills_metadata"]}
    return {"status":"framework_ok","versions":installed,"checkpoint_reopen":True,
            "memory_loaded": True, "skills_discovered": sorted(expected_skills),
            "skill_read": True, "skill_saved_and_rediscovered": True,
            "dialogue_continued": True, "new_thread_isolated": True}

def check_work_profile():
    from vanilla_ugk_profile import load_work_profile
    try:
        load_work_profile()
    except (OSError, ValueError):
        return {"status":"profile_unavailable","network_requests":0}
    return {"status":"work_profile_ready","network_requests":0,"server_permissions_verified":False}

def handle(payload):
    started=time.perf_counter()
    if not isinstance(payload,dict) or not isinstance(payload.get("question"),str) or not payload["question"].strip():
        return {"status":"invalid","answer":"Введи вопрос.","trace":[],"metrics":{"provider_calls":0,"mcp_calls":0}}
    from vanilla_live import run
    return run(payload, graph)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--json",action="store_true")
    parser.add_argument("--check",action="store_true")
    parser.add_argument("--check-profile",action="store_true")
    args=parser.parse_args()
    if args.check_profile:
        out=check_work_profile()
    elif args.check:
        try:out=framework_check()
        except Exception as e:out={"status":"framework_error","type":type(e).__name__,"detail":str(e)[:320],"versions":versions()}
    elif args.json:
        try:
            raw=sys.stdin.buffer.read(20001)
            out=handle(json.loads(raw)) if len(raw)<=20000 else handle(None)
        except (ValueError,UnicodeError):out=handle(None)
    else:
        out={"status":"blocked","answer":"Сначала проверь SDK (--check) и серверную политику MCP. Для интерфейса используй vanilla_web.py."}
    print(json.dumps(out,ensure_ascii=True),flush=True)

if __name__=="__main__":main()
