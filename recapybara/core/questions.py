"""«Автоответ»: is a transcript phrase a question someone expects an answer to?

Speech recognition puts "?" at the end of most questions; when it does not, a question word at the start
(что, как, почему, чи, what, how…) is enough. Short remarks ("Да?", "Понятно?", "Всё ясно?") are not questions to answer."""
import re

AUTO_SOURCES = {"them": "Только собеседник", "all": "Все голоса", "me": "Только я"}

_WORDS = (
    # ru
    "что", "чем", "чего", "чему", "как", "какой", "какая", "какое", "какие", "каким", "каких", "какую", "каков",
    "почему", "зачем", "когда", "где", "куда", "откуда", "кто", "кого", "кому", "сколько", "чей", "чья", "чьё",
    "можно ли", "нужно ли", "верно ли", "правда ли", "есть ли", "является ли", "объясните", "объясни",
    "расскажите", "расскажи", "назовите", "назови", "дайте определение", "определите", "докажите",
    "найдите", "вычислите", "решите", "сравните", "перечислите", "приведите пример",
    # uk
    "що", "чому", "навіщо", "коли", "де", "куди", "звідки", "хто", "кого", "кому", "скільки", "який", "яка",
    "яке", "які", "яким", "яких", "як", "чи", "поясніть", "поясни", "розкажіть", "розкажи", "назвіть",
    "наведіть приклад", "знайдіть", "обчисліть", "розв'яжіть", "доведіть", "порівняйте", "визначте",
    # en
    "what", "why", "how", "when", "where", "who", "whom", "whose", "which", "can you", "could you", "is it",
    "are there", "is there", "do you", "does", "explain", "describe", "define", "name the", "give an example",
)
_START = re.compile(r"^(?:ну|а|и|так|итак|скажите|скажіть|тобто|то есть|so|and|ok|okay)?[\s,]*(?:" +
                    "|".join(re.escape(w) for w in sorted(_WORDS, key=len, reverse=True)) + r")\b", re.I)
_TASK = re.compile(r"^(?:ну|а|и|так|итак|тепер|теперь|now)?[\s,]*(?:объясните|объясни|расскажите|назовите|определите|"
                   r"докажите|найдите|вычислите|решите|сравните|перечислите|приведите пример|дайте определение|"
                   r"поясніть|розкажіть|назвіть|наведіть приклад|знайдіть|обчисліть|розв'яжіть|доведіть|порівняйте|"
                   r"визначте|explain|describe|define|name the|give an example|find|solve|calculate|prove)\b", re.I)
# tag questions and checks of attention: not worth an answer
_TRIVIAL = re.compile(r"^(?:да|нет|так|ага|ок|окей|правда|понятно|ясно|всё ясно|все ясно|все понятно|"
                      r"всё понятно|вопросы есть|есть вопросы|слышно|меня слышно|видно|готовы|"
                      r"зрозуміло|чути|мене чути|є питання|питання є|готові|right|ok|okay|clear|any questions|"
                      r"can you hear me|is that clear)[\s?!.…]*$", re.I)


def is_question(text: str) -> bool:
    t = re.sub(r"\s+", " ", (text or "")).strip(" -—–\"«»'")
    words = re.findall(r"[\w'’-]+", t)
    if len(words) < 3 or _TRIVIAL.match(t):
        return False
    if "?" in t[-3:] or re.search(r"\?\s", t):
        return True
    if t[-1:] in ".!…":  # recognised as a statement: only a task ("Найдите…", "Explain…") still counts
        return bool(_TASK.match(t))
    return bool(_START.match(t))
