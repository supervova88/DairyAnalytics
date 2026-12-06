# Технические источники
Ссылки из архитектурного отчёта; актуальность и применимость к установленной версии проверять перед реализацией.
- https://docs.langchain.com/oss/python/deepagents/overview
- https://docs.langchain.com/oss/python/deepagents/customization
- https://docs.langchain.com/oss/python/deepagents/memory
- https://docs.langchain.com/oss/python/deepagents/skills
- https://docs.langchain.com/oss/python/deepagents/backends
- https://docs.langchain.com/oss/python/deepagents/context-engineering
- https://docs.langchain.com/oss/python/deepagents/profiles
- https://docs.langchain.com/oss/python/deepagents/permissions
- https://docs.langchain.com/oss/python/langgraph/persistence
- https://github.com/langchain-ai/deepagents

Приоритет: исходный код установленного SDK и соответствующая версия документации. Проверять create_deep_agent, MemoryMiddleware, SkillsMiddleware, FilesystemMiddleware, compute_summarization_defaults, create_summarization_middleware, HarnessProfile. Изучать официальные примеры и материалы LangChain Academy. Не считать /remember, консолидацию памяти и самосоздание навыков автоматически включёнными функциями SDK: проверить конкретную реализацию, условия и ограничения.

## Текущее использование Memory и Skills (проверено 06.12.2026)
Установлено: `deepagents==0.7.44`, `langchain==1.5.2`, `langchain-core==1.9.1`, `langgraph==1.2.25`, `langgraph-checkpoint-sqlite==3.1.3`. В `vanilla_agent.py::graph` передаются `memory=["/AGENTS.md", "/preferences/AGENTS.md"]` и `skills=["/skills/"]`; в `vanilla_live.py::investigate` создаётся каталог предпочтений. Обе AGENTS-памяти загружаются штатным `MemoryMiddleware` из `deepagents/middleware/memory.py`; навыки выявляются и читаются штатным `SkillsMiddleware` из `deepagents/middleware/skills.py` в режиме прогрессивного раскрытия. FilesystemBackend предоставляет штатные `read_file`, `write_file`, `edit_file`, `ls`, `glob`, `grep`.

Официальные страницы: [Memory](https://docs.langchain.com/oss/python/deepagents/memory), [Skills](https://docs.langchain.com/oss/python/deepagents/skills). Memory подключает несколько файлов и делает их доступными межсессионно, если backend сохраняет файлы; Skills предназначены для переиспользуемых процедур и загружаются по мере необходимости. Установленный source проверен локально; текущая конфигурация файловая и общая для экземпляра агента. Она не реализует изоляцию предпочтений по user ID. Это ограничение нельзя считать закрытым официальным описанием user-scoped Store, поскольку приложение не предоставляет штатной идентичности/Store namespace.

