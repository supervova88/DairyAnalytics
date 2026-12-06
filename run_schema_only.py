"""Vanilla discovery acceptance: actual UGK structural subset, no access to UGK or records."""
import json, os, re, tempfile, time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from vanilla_agent import graph, ROOT
from ugk_spend_budget import QuestionSpendBudget
from langchain_core.tools import tool
from langchain_anthropic import ChatAnthropic
from langgraph.checkpoint.memory import InMemorySaver
import httpx2
# Previously verified in MCP get_metadata. This is a fixed, partial structural snapshot.
schema={
"РегистрСведений.ТекущиеСостоянияЖивотных":"Животное:Справочник.Животные Ферма:Справочник.Фермы Секция:Справочник.Секции НомерЛактации:Число СостояниеЖивотного:Перечисление.СостоянияДойногоЖивотного ДеньСтельности:Число ДатаОтела:Дата ДатаРождения:Дата ДатаЗапуска:Дата ДатаПоследнегоОсеменения:Дата Архивное:Булево ОшибочноЗаведенное:Булево ТестНаСтельностьРезультатПоследнего:Перечисление.СтатусыСтельности",
"Справочник.Животные":"Пол:Перечисление.ПолЖивотного ТекущаяФерма:Справочник.Фермы",
"Справочник.Фермы":"Наименование:Строка ПометкаУдаления:Булево",
"РегистрСведений.Заболевания":"Животное:Справочник.Животные Ферма:Справочник.Фермы Болезнь:Справочник.Болезни ДатаНачалаЛечения:Дата ДатаОкончанияЛечения:Дата ДатаОкончанияЛеченияПлановая:Дата НомерЛактации:Число ДеньЛактации:Число",
"Справочник.Болезни":"Наименование:Строка",
"РегистрСведений.ДвижениеЖивотногоВСтаде":"Животное:Справочник.Животные Ферма:Справочник.Фермы Период:Дата ДатаДвижения:Дата",
"РегистрСведений.ВыбытияЖивотных":"Животное:Справочник.Животные Ферма:Справочник.Фермы ДатаВыбытия:Дата Болезнь:Справочник.Болезни",
"РегистрСведений.Осеменения":"Ферма:Справочник.Фермы Животное:Справочник.Животные НомерЛактации:Число ДатаОсеменения:Дата Период:Дата",
"РегистрСведений.ПоказателиОтела":"Животное:Справочник.Животные Ферма:Справочник.Фермы ДатаОтела:Дата НомерЛактации:Число КоличествоТелят:Число",
"РегистрНакопления.ПриходМолока":"Ферма:Справочник.Фермы Период:Дата Масса:Число",
"РегистрНакопления.Кормление":"Ферма:Справочник.Фермы Период:Дата Рацион:Справочник.Рационы ГруппаКормления:Справочник.ГруппыКормления ДатаНачалаВыполнения:Дата ДатаОкончанияВыполнения:Дата",
"РегистрСведений.ИсторияСменыРационаГруппКормления":"Период:Дата ГруппаКормления:Справочник.ГруппыКормления Рацион:Справочник.Рационы",
"РегистрНакопления.Надои":"Ферма:Справочник.Фермы Период:Дата Масса:Число Активность:Булево",
"РегистрНакопления.НадоиСуточные":"Ферма:Справочник.Фермы Период:Дата МассаРассчетная:Число Активность:Булево",
}
qs=["Сколько животных на [название фермы]?","Сколько тёлок на [название фермы]?","Сколько нетелей на [название фермы]?","Покажи структуру стада на [название фермы].","Покажи динамику мастита за последние шесть месяцев на [название фермы]."]
key=os.environ.pop("DEEPSEEK_API_KEY")
def run(i,q):
    b=QuestionSpendBudget(); trace=[]; usage=[]; start=time.perf_counter()
    def response(r):
        if r.status_code==200:
            try:usage.append(r.json().get("usage",{}))
            except Exception:pass
    def reserve(req):
        if time.perf_counter()-start>120:raise RuntimeError("deadline")
        b.reserve(req)
    @tool
    def get_metadata(name_mask: str="", filter: str="", meta_type: str="", limit:int=30) -> dict:
        """Поиск объектов или схема точного объекта по полному имени. Источник: зафиксированный неполный срез реальной схемы UGK без производственных записей."""
        names=[n for n in sorted(schema) if (not filter or filter.casefold()==n.casefold()) and (not meta_type or n.split(".")[0].casefold()==meta_type.casefold()) and name_mask.casefold() in n.casefold()][:max(1,min(30,limit))]
        trace.append({"tool":"get_metadata","mask":name_mask,"filter":filter,"type":meta_type,"hits":names})
        return {"objects":[{"name":n,"fields":dict(x.split(":",1) for x in schema[n].split())} if filter else {"name":n} for n in names]}
    @tool
    def draft_query(query:str, params:dict|None=None) -> dict:
        """Записать черновик запроса на языке 1С и его параметры для проверки. Не выполняет запрос и не возвращает данные."""
        trace.append({"tool":"draft_query","query":query,"params":params})
        return {"saved":True,"executed":False}
    try:
        with httpx2.Client(timeout=40,follow_redirects=False,event_hooks={"request":[reserve],"response":[b.settle,response]}) as client:
            model=ChatAnthropic(model="deepseek-v4-pro",api_key=key,base_url="https://api.deepseek.com/anthropic",max_tokens=2600,max_retries=0,timeout=38,disable_streaming=True,http_client=client,thinking={"type":"enabled","budget_tokens":1024},model_kwargs={"output_config":{"effort":"low"}})
            with tempfile.TemporaryDirectory(prefix="schema-only-",dir=ROOT) as p:
                w=Path(p);(w/"AGENTS.md").write_text("",encoding="utf-8");(w/"skills").mkdir()
                g=graph(model,[get_metadata,draft_query],InMemorySaver(),w)
                out=g.invoke({"messages":[{"role":"user","content":q+"\nДля этого теста доступен только срез схемы, без исполнения на 1С. Изучи схему инструментом, составь черновик запроса и передай его в draft_query. Если без данных вывод невозможен, обозначь допущение. Не придумывай цифры. Текущая дата: 05.12.2026."}]},{"configurable":{"thread_id":str(i)},"recursion_limit":45})
                m=out["messages"][-1]
                final=m.content if isinstance(m.content,str) else "\n".join(x.get("text","") for x in m.content if isinstance(x,dict) and x.get("type")=="text")
        status="finished"
    except Exception as e:
        status=type(e).__name__+(f":HTTP_{e.status_code}" if hasattr(e,"status_code") else "")
        final=""
    row={"case":i,"question":q,"status":status,"seconds":round(time.perf_counter()-start,2),"trace":trace,"answer":final,"usage":usage,"spend":b.snapshot()}
    return row
with ThreadPoolExecutor(max_workers=5) as pool:
    rows=list(pool.map(lambda x: run(*x),enumerate(qs,1)))
path=ROOT/"VANILLA_SCHEMA_ONLY_RESULTS.json"
path.write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding="utf-8")
for r in rows:
    print(json.dumps({k:v for k,v in r.items() if k not in ("trace","answer","usage")},ensure_ascii=True),flush=True)

