# Жизненный цикл задачи: таблица состояний

Собирается командой `python3 tests/lifecycle_model.py --doc` из трёх источников; руками не правится.

- `tests/task_lifecycle.yaml` — что код делает в каждой паре «положение × событие». Снято с кода.
- `tests/task_lifecycle_rules.yaml` — что из этого задумано, что так вышло, какие нарушения относятся к каким находкам. Пишется руками.
- `tests/lifecycle_model.py` — положения, события и инварианты; `tests/test_lifecycle_table.py` — тесты.

Набор настроек: `game` из `tests/cycle_invariants.py` (все выключатели включены, правило «не доказано» как у игры). Инварианты и случайные последовательности проверяются на обоих наборах.

## Итог в числах

- Пар «положение × событие»: **1340** (20 положений, 76 событий).
- Задумано: 759. Так вышло, намерение неизвестно: 357. Не случается при нынешних вызовах, защита только у вызывающего кода: 224.
- Находок: **15**. Высокая тяжесть: 1, средняя: 6, низкая: 8.
- Пар, которые нарушают хотя бы один инвариант: 363.

## Положения задачи

Состояний в хранилище тринадцать (`store.TASK_STATES`). Код различает внутри них больше: задача в `in_progress` бывает четырёх видов, в `ready` трёх, в `blocked` и `review` двух. Таблица ведётся по положениям.

| Положение | Состояние | Что это | Вопрос | Аренда | Для зависимой задачи | Само по себе нарушает |
|---|---|---|---|---|---|---|
| `proposed` | proposed | идея: ждёт, пока PO её поднимет или закроет | — | — | waits | — |
| `ready` | ready | готова к работе, ничего её не держит | — | — | waits | — |
| `ready.successor` | ready | замена: PO завёл её вместо застрявшей задачи, по которой владелец уже ответил; своих запусков нет | — | — | waits | — |
| `ready.question` | ready | возвращена в ready, а её вопрос ещё открыт (`blocked_by` указывает на открытый вопрос) | po | — | waits | — |
| `claimed` | claimed | место взяло задачу, аренда жива (миг между ready и in_progress) | — | есть | waits | — |
| `in_progress.running` | in_progress | запуск роли идёт: `assignee_run` и живая аренда | — | есть | waits | — |
| `in_progress.orphan` | in_progress | запуск пропал: `assignee_run` остался, аренды нет | — | — | waits | — |
| `in_progress.returned` | in_progress | ревью вернуло на доработку: есть `last_review` | — | — | waits | — |
| `in_progress.partial` | in_progress | последний итог частичный: продолжит следующий запуск | — | — | waits | — |
| `review` | review | ждёт ревью без слияния («изменений не требуется») | — | — | waits | — |
| `review.pre_merge` | review | видимая правка: коммит на ветке задачи, ревью до слияния (`pre_merge`) | — | — | waits | — |
| `released` | released | слита, ждёт ревью | — | — | met_at_merge | — |
| `accepted` | accepted | принята ревью, ждёт замера или закрытия | — | — | met | — |
| `measured` | measured | замер записан (миг перед done) | — | — | met | L3 |
| `done` | done | закрыта после приёмки | — | — | met | — |
| `blocked.question` | blocked | стоит, к ней привязан открытый вопрос PO | po | — | waits | — |
| `blocked.bare` | blocked | стоит без вопроса: только запись в истории | — | — | waits | L3, L7 |
| `waiting_owner` | waiting_owner | ждёт владельца: к ней привязан открытый вопрос владельцу | owner | — | waits | — |
| `rejected` | rejected | закрыта PO без результата | — | — | dead: rejected | — |
| `deferred` | deferred | отложена (онбординг или оператор) | — | — | waits | — |

«Для зависимой задачи»: `met` — зависимость выполнена; `met_at_merge` — выполнена при `dependencies.at_merge`; `waits` — зависимая ждёт молча; `dead: …` — не будет выполнена никогда, PO получает вопрос.

## События и действующие лица

| Событие | Кто | Что происходит | Где в коде |
|---|---|---|---|
| `cli_move_busy` | оператор | `team task move --force`, пока дорожка идущего цикла держит задачу | `team/cli.py _move_task` |
| `cli_take` | оператор | `team task take`: оператор берёт задачу себе | `team/cli.py _hold_task → store.hold_task` |
| `cli_give` | оператор | `team task give`: оператор возвращает задачу | `team/cli.py _hold_task → store.give_task` |
| `cli_prio` | оператор | `team task prio --priority P1` | `team/cli.py _prio_task` |
| `ask_po` | роль | роль задаёт PO вопрос по задаче | `store.ask(to=po, task_id)` |
| `ask_owner` | PO | вопрос владельцу по задаче (`owner_questions` с `task_id`) | `store.ask(to=owner, task_id)` |
| `ask_po_again` | роль | роль снова задаёт вопрос, на который уже ответили за последние 72 часа | `store.ask: повтор отвеченного вопроса` |
| `ask_same_as_other` | роль | роль задаёт вопрос, который уже открыт от другой задачи; затем PO отвечает на него | `store.ask: повтор открытого вопроса без задачи в `blocks`` |
| `answer_po` | PO | PO отвечает на вопрос, привязанный к задаче | `store.answer(by=po)` |
| `answer_po_second_time` | PO | задача второй раз задала тот же вопрос (позже 72 часов), PO ответил снова | `store.answer: task.restart_suppressed` |
| `answer_po_later` | PO | PO отвечает и откладывает запуск (`not_before`) | `store.answer(by=po, not_before)` |
| `answer_deputy` | заместитель | заместитель отвечает на вопрос владельцу | `team/deputy.py → store.answer(by=deputy)` |
| `answer_owner` | владелец | владелец отвечает на свой вопрос (`team answer`) | `team/cli.py cmd_answer → store.answer(by=owner)` |
| `lease_expired` | диспетчер | аренда запуска истекла | `cycle.release_stale_claims` |
| `orphan_sweep` | диспетчер | уборка перед посадкой мест: задачи за пропавшим запуском | `cycle.release_orphans` |
| `crash` | диспетчер | код диспетчера упал, пока вёл задачу | `cycle.crash_release` |
| `crash_3rd` | диспетчер | третье такое падение подряд | `cycle.crash_release (CRASHES_MAX)` |
| `review_pass` | ревьюер | вердикт ревью: принято | `cycle.apply_review` |
| `review_fail` | ревьюер | вердикт ревью: не принято, первый раз | `cycle.apply_review` |
| `review_fail_2nd` | ревьюер | вердикт ревью: не принято второй раз | `cycle.apply_review + ask_after_review` |
| `review_unproven_3rd` | ревьюер | третье «не доказано» подряд | `cycle.apply_review → return_from_review` |
| `review_unproven_last` | ревьюер | третье «не доказано» после двух возвратов | `cycle.apply_review → blocked + вопрос` |
| `review_run_failed_3rd` | ревьюер | запуск ревью не дал ответа третий раз (попытки среды исчерпаны) | `cycle.apply_review: review failed to run 3×` |
| `po_close` | PO | PO закрывает задачу (`close_tasks`) | `cycle._apply_po` |
| `po_promote` | PO | PO поднимает задачу в работу (`promote_tasks`) | `cycle._apply_po` |
| `po_return` | PO | PO возвращает стоящую задачу в работу (`return_tasks`) | `cycle.apply_task_returns` |
| `po_return_3rd` | PO | PO возвращает задачу в третий раз | `cycle.apply_task_returns (REVIEW_ASKS_MAX)` |
| `measure_close` | диспетчер | фаза замера закрывает принятую задачу без замера (`measure.by_day`) | `cycle.close_unmeasured` |
| `measure_analyst` | аналитик | замер аналитика: принятая давно задача измерена и закрыта | `cycle.measure_with_analyst` |
| `stuck_guard` | диспетчер | цель провалилась столько раз, что нужен новый план | `cycle.guard_replan` |
| `no_commit_guard` | диспетчер | разработчик дважды сдал «готово» без коммита | `cycle.guard_no_commit_loop` |
| `merge_conflict` | диспетчер | ветка задачи не сливается: конфликт | `cycle.merge_conflict_back` |
| `merge_conflict_last` | диспетчер | конфликт слияния в последний разрешённый раз | `cycle.merge_conflict_back (max_merge_conflicts)` |
| `needs_context` | роль | роль остановилась: ей не хватает данных | `cycle.ask_for_context` |
| `budget_split` | диспетчер | запуск упёрся в предел расхода | `cycle.budget_split` |
| `execute_done` | диспетчер + разработчик | фаза исполнения: место берёт задачу, запуск сдаёт работу с коммитом | `cycle.phase_execute → exec_developer → merge_task` |
| `review_phase` | диспетчер + ревьюер | фаза ревью: кого берёт ревью и чем кончается «принято» | `cycle.phase_review → review_task` |
| `seat_beside_review_lane` | диспетчер | место ищет работу, пока задачу держит дорожка ревью этого же цикла | `cycle.seat_lane: lanes.busy` |
| `execute_no_commit` | диспетчер + разработчик | фаза исполнения, запуск разработчика: «готово» без коммита | `cycle.exec_developer` |
| `execute_question` | диспетчер + разработчик | фаза исполнения, запуск разработчика: вопрос вместо работы | `cycle.exec_developer` |
| `execute_needs_context` | диспетчер + разработчик | фаза исполнения, запуск разработчика: «не хватает данных» | `cycle.exec_developer` |
| `execute_partial` | диспетчер + разработчик | фаза исполнения, запуск разработчика: частичный итог | `cycle.exec_developer` |
| `execute_failed` | диспетчер + разработчик | фаза исполнения, запуск разработчика: нет ответа | `cycle.exec_developer` |
| `execute_killed` | диспетчер + разработчик | фаза исполнения, запуск разработчика: остановлен по времени | `cycle.exec_developer` |
| `execute_signalled` | диспетчер + разработчик | фаза исполнения, запуск разработчика: убит сигналом другого процесса | `cycle.exec_developer` |
| `execute_outage` | диспетчер + разработчик | фаза исполнения, запуск разработчика: отказ сервиса | `cycle.exec_developer` |
| `execute_over_budget` | диспетчер + разработчик | фаза исполнения, запуск разработчика: предел расхода | `cycle.exec_developer` |
| `execute_raises` | диспетчер + разработчик | фаза исполнения, запуск разработчика: код диспетчера упал | `cycle.exec_developer` |
| `execute_question_again` | диспетчер + разработчик | фаза исполнения: роль задаёт тот же вопрос, на который PO уже ответил | `cycle.exec_developer → store.ask: повтор отвеченного вопроса` |
| `execute_failed_3rd` | диспетчер + разработчик | фаза исполнения: запуск без ответа, третья попытка | `cycle.exec_developer: attempts >= 3` |
| `cli_move:<состояние>` | оператор | `team task move --to <состояние>`, 13 событий | `team/cli.py _move_task → store.transition` |
| `cli_move_force:<состояние>` | оператор | то же с `--force`, 13 событий | `store.transition(force=True)` |

## Инварианты

- **L1.** Принятая или слитая задача, которая закрыта (accepted, measured, done), для зависимых задач выполнена, чем бы она ни закрылась.
- **L2.** После события на задаче не остаётся отметки дорожки, а аренда остаётся только у задачи в claimed или in_progress.
- **L3.** Из любого незакрытого положения есть выход: следующий шаг машины, открытый вопрос или действие роли.
- **L4.** Команда оператора либо выполняется, либо отказывает кодом возврата и понятной строкой, без исключения и без изменения задачи.
- **L5.** Сбой запуска одной задачи не меняет состояние чужих задач и не закрывает пополнение мест.
- **L6.** Роль задачи однозначно задаёт способ исполнения; сочетание роли и типа, которое исполнить нельзя, отвергается при создании.
- **L7.** У задачи в blocked есть причина в истории и адресат: открытый вопрос, привязанный к ней, или запрос нового плана у PO.
- **L8.** Задача не уходит из ожидания, пока открыт вопрос, которого она ждёт; ответ на вопрос двигает все задачи, которые его ждали.
- **L9.** Закрытая задача (done, rejected) не меняет состояние без явного решения человека.
- **L10.** Когда задача закрывается, привязанные к ней открытые вопросы закрываются вместе с ней.
- **L11.** Если роль остановилась с вопросом, задача ждёт ответа: она в blocked или waiting_owner с открытым привязанным вопросом.
- **L12.** Задачу без единой собственной неудачи диспетчер не останавливает как застрявшую за неудачи других задач цепочки.

L5 и L6 проверяют отдельные тесты (пополнение мест, роль и тип); остальные считаются на каждой паре и на каждом шаге случайной последовательности. Правила И1–И14 целого цикла из `tests/cycle_invariants.py` остаются как были и проверяются на случайных циклах.

## Таблица переходов

Как читать клетку: `·` — состояние не изменилось; `→ work` — новое состояние; `✗` — исключение; `отказ` — код возврата 2 или 75 со строкой; `(N зап.)` — сколько запусков роли было; `~` — так вышло, намерение неизвестно; **F-NN** — находка; в скобках — пара, которая при нынешних вызовах не случается. Сокращения: prop = proposed, claim = claimed, work = in_progress, rev = review, rel = released, acc = accepted, meas = measured, block = blocked, owner = waiting_owner, rej = rejected, defer = deferred. Поля, события журнала, вопрос и аренда каждой клетки лежат в `tests/task_lifecycle.yaml`.

### Оператор: `team task move` без `--force`

| Положение | `proposed` | `ready` | `claimed` | `in_progress` | `review` | `accepted` | `released` | `measured` | `done` | `blocked` | `waiting_owner` | `rejected` | `deferred` |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `proposed` | ✗ **F-01** | → ready | ✗ **F-01** | ✗ **F-01** | отказ | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | → rej | → defer |
| `ready` | ✗ **F-01** | ✗ **F-01** | → claim ~ **F-06** | ✗ **F-01** | отказ | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | → block ~ **F-06** | → owner ~ **F-06** | → rej | → defer |
| `ready.successor` | ✗ **F-01** | ✗ **F-01** | → claim ~ **F-06** | ✗ **F-01** | отказ | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | → block ~ **F-06** | → owner ~ **F-06** | → rej | → defer |
| `ready.question` | ✗ **F-01** | ✗ **F-01** | → claim ~ | ✗ **F-01** | отказ | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | → block ~ | → owner ~ **F-06** | → rej **F-09** | → defer |
| `claimed` | ✗ **F-01** | → ready | ✗ **F-01** | → work ~ | отказ | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** |
| `in_progress.running` | ✗ **F-01** | → ready | ✗ **F-01** | ✗ **F-01** | отказ | ✗ **F-01** | → rel **F-08** | ✗ **F-01** | ✗ **F-01** | → block ~ **F-06** | → owner ~ **F-06** | ✗ **F-01** | ✗ **F-01** |
| `in_progress.orphan` | ✗ **F-01** | → ready | ✗ **F-01** | ✗ **F-01** | отказ | ✗ **F-01** | → rel | ✗ **F-01** | ✗ **F-01** | → block ~ **F-06** | → owner ~ **F-06** | ✗ **F-01** | ✗ **F-01** |
| `in_progress.returned` | ✗ **F-01** | → ready | ✗ **F-01** | ✗ **F-01** | → rev | ✗ **F-01** | → rel | ✗ **F-01** | ✗ **F-01** | → block ~ **F-06** | → owner ~ **F-06** | ✗ **F-01** | ✗ **F-01** |
| `in_progress.partial` | ✗ **F-01** | → ready | ✗ **F-01** | ✗ **F-01** | отказ | ✗ **F-01** | → rel | ✗ **F-01** | ✗ **F-01** | → block ~ **F-06** | → owner ~ **F-06** | ✗ **F-01** | ✗ **F-01** |
| `review` | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | → work ~ | ✗ **F-01** | → acc | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | → block ~ **F-06** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** |
| `review.pre_merge` | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | → work ~ | ✗ **F-01** | → acc | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | → block ~ **F-06** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** |
| `released` | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | → work ~ | → rev | → acc | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | → block ~ **F-06** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** |
| `accepted` | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | → rel | → meas ~ **F-06** | → done | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** |
| `measured` | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | → done | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** |
| `done` | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** |
| `blocked.question` | ✗ **F-01** | → ready | ✗ **F-01** | → work ~ **F-06** | отказ | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | → owner ~ **F-06** | → rej **F-09** | → defer |
| `blocked.bare` | ✗ **F-01** | → ready | ✗ **F-01** | → work ~ | отказ | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | → owner ~ | → rej | → defer |
| `waiting_owner` | ✗ **F-01** | → ready | ✗ **F-01** | → work ~ **F-06** | отказ | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | → rej **F-09** | → defer |
| `rejected` | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | отказ | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** |
| `deferred` | ✗ **F-01** | → ready | ✗ **F-01** | ✗ **F-01** | отказ | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | ✗ **F-01** | → rej | ✗ **F-01** |

### Оператор: `team task move --force`

| Положение | `proposed` | `ready` | `claimed` | `in_progress` | `review` | `accepted` | `released` | `measured` | `done` | `blocked` | `waiting_owner` | `rejected` | `deferred` |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `proposed` | · ~ | → ready | → claim ~ **F-06** | → work ~ | → rev ~ | → acc ~ | → rel ~ | → meas ~ **F-06** | → done ~ | → block ~ **F-06** | → owner ~ **F-06** | → rej | → defer ~ |
| `ready` | → prop ~ | · | → claim ~ **F-06** | → work ~ | → rev ~ | → acc ~ | → rel ~ | → meas ~ **F-06** | → done ~ | → block ~ **F-06** | → owner ~ **F-06** | → rej | → defer ~ |
| `ready.successor` | → prop ~ | · | → claim ~ **F-06** | → work ~ | → rev ~ | → acc ~ | → rel ~ | → meas ~ **F-06** | → done ~ | → block ~ **F-06** | → owner ~ **F-06** | → rej | → defer ~ |
| `ready.question` | → prop ~ | · | → claim ~ | → work ~ | → rev ~ | → acc ~ | → rel ~ | → meas ~ **F-06** | → done ~ **F-09** | → block ~ | → owner ~ **F-06** | → rej **F-09** | → defer ~ |
| `claimed` | → prop ~ **F-08** | → ready | · ~ | → work ~ | → rev ~ **F-08** | → acc ~ **F-08** | → rel ~ **F-08** | → meas ~ **F-06, F-08** | → done ~ | → block ~ **F-06** | → owner ~ **F-06** | → rej | → defer ~ |
| `in_progress.running` | → prop ~ **F-08** | → ready | → claim ~ | · ~ | → rev ~ **F-08** | → acc ~ **F-08** | → rel ~ **F-08** | → meas ~ **F-06, F-08** | → done ~ | → block ~ **F-06** | → owner ~ **F-06** | → rej | → defer ~ |
| `in_progress.orphan` | → prop ~ | → ready | → claim ~ | · ~ | → rev ~ | → acc ~ | → rel ~ | → meas ~ **F-06** | → done ~ | → block ~ **F-06** | → owner ~ **F-06** | → rej | → defer ~ |
| `in_progress.returned` | → prop ~ | → ready | → claim ~ | · ~ | → rev ~ | → acc ~ | → rel ~ | → meas ~ **F-06** | → done ~ | → block ~ **F-06** | → owner ~ **F-06** | → rej | → defer ~ |
| `in_progress.partial` | → prop ~ | → ready | → claim ~ | · ~ | → rev ~ | → acc ~ | → rel ~ | → meas ~ **F-06** | → done ~ | → block ~ **F-06** | → owner ~ **F-06** | → rej | → defer ~ |
| `review` | → prop ~ | → ready | → claim ~ **F-06** | → work ~ | · ~ | → acc ~ | → rel ~ | → meas ~ **F-06** | → done ~ | → block ~ **F-06** | → owner ~ **F-06** | → rej | → defer ~ |
| `review.pre_merge` | → prop ~ | → ready | → claim ~ **F-06** | → work ~ | · ~ | → acc ~ | → rel ~ | → meas ~ **F-06** | → done ~ | → block ~ **F-06** | → owner ~ **F-06** | → rej | → defer ~ |
| `released` | → prop ~ | → ready | → claim ~ | → work ~ | → rev ~ | → acc ~ | · ~ | → meas ~ **F-06** | → done ~ | → block ~ **F-06** | → owner ~ **F-06** | → rej | → defer ~ |
| `accepted` | → prop ~ | → ready | → claim ~ | → work ~ | → rev ~ | · ~ | → rel ~ | → meas ~ **F-06** | → done ~ | → block ~ **F-06** | → owner ~ **F-06** | → rej | → defer ~ |
| `measured` | → prop ~ | → ready | → claim ~ | → work ~ | → rev ~ | → acc ~ | → rel ~ | · ~ | → done ~ | → block ~ **F-06** | → owner ~ | → rej | → defer ~ |
| `done` | → prop ~ | → ready | → claim ~ | → work ~ | → rev ~ | → acc ~ | → rel ~ | → meas ~ **F-06** | · ~ | → block ~ **F-06** | → owner ~ **F-06** | → rej | → defer ~ |
| `blocked.question` | → prop ~ | → ready | → claim ~ | → work ~ **F-06** | → rev ~ | → acc ~ | → rel ~ | → meas ~ **F-06** | → done ~ **F-09** | · ~ | → owner ~ **F-06** | → rej **F-09** | → defer ~ |
| `blocked.bare` | → prop ~ | → ready | → claim ~ | → work ~ | → rev ~ | → acc ~ | → rel ~ | → meas ~ | → done ~ | · ~ | → owner ~ | → rej | → defer ~ |
| `waiting_owner` | → prop ~ | → ready | → claim ~ | → work ~ **F-06** | → rev ~ | → acc ~ | → rel ~ | → meas ~ **F-06** | → done ~ **F-09** | → block ~ | · ~ | → rej **F-09** | → defer ~ |
| `rejected` | → prop ~ | → ready | → claim ~ **F-06** | → work ~ | → rev ~ | → acc ~ | → rel ~ | → meas ~ **F-06** | → done ~ | → block ~ **F-06** | → owner ~ **F-06** | · | → defer ~ |
| `deferred` | → prop ~ | → ready | → claim ~ **F-06** | → work ~ | → rev ~ | → acc ~ | → rel ~ | → meas ~ **F-06** | → done ~ | → block ~ **F-06** | → owner ~ **F-06** | → rej | · ~ |

### Оператор: остальные команды

| Положение | `cli_move_busy` | `cli_take` | `cli_give` | `cli_prio` |
|---|---|---|---|---|
| `proposed` | отказ | · | · | · |
| `ready` | отказ | · | · | · |
| `ready.successor` | отказ | · | · | · |
| `ready.question` | отказ | · | · | · |
| `claimed` | отказ | · | · | · |
| `in_progress.running` | отказ | · | · | · |
| `in_progress.orphan` | отказ | · | · | · |
| `in_progress.returned` | отказ | · | · | · |
| `in_progress.partial` | отказ | · | · | · |
| `review` | отказ | · | · | · |
| `review.pre_merge` | отказ | · | · | · |
| `released` | отказ | · | · | · |
| `accepted` | отказ | · | · | · |
| `measured` | отказ | · | · | · |
| `done` | отказ | · | · | · |
| `blocked.question` | отказ | · | · | · |
| `blocked.bare` | отказ | · | · | · |
| `waiting_owner` | отказ | · | · | · |
| `rejected` | отказ | · | · | · |
| `deferred` | отказ | · | · | · |

### Вопросы и ответы

| Положение | `ask_po` | `ask_owner` | `ask_po_again` | `ask_same_as_other` | `answer_po` | `answer_po_second_time` | `answer_po_later` | `answer_deputy` | `answer_owner` | `needs_context` |
|---|---|---|---|---|---|---|---|---|---|---|
| `proposed` | · ~ | · ~ | · ~ | · ~ | · | · ~ | · | · | · | (·) |
| `ready` | → block | → owner | · ~ | → block ~ **F-03** | · | → block ~ **F-14** | · | · | · | (→ block) |
| `ready.successor` | → block | → owner | · ~ | → block ~ **F-03** | · | → block ~ **F-14** | · | · | · | (→ block) |
| `ready.question` | → block | → owner | → block ~ | · ~ | · | · ~ | · | · | · | (→ block) |
| `claimed` | · ~ | · ~ | · ~ | · ~ | · | · ~ | · | · | · | (·) |
| `in_progress.running` | → block | → owner | · ~ | → block ~ **F-03** | · | → block ~ **F-14** | · | · | · | → block |
| `in_progress.orphan` | → block | → owner | · ~ | → block ~ **F-03** | · | → block ~ **F-14** | · | · | · | → block |
| `in_progress.returned` | → block | → owner | · ~ | → block ~ **F-03** | · | → block ~ **F-14** | · | · | · | → block |
| `in_progress.partial` | → block | → owner | · ~ | → block ~ **F-03** | · | → block ~ **F-14** | · | · | · | → block |
| `review` | → block | · ~ | · ~ | → block ~ **F-03** | · | → block ~ **F-14** | · | · | · | (→ block) |
| `review.pre_merge` | → block | · ~ | · ~ | → block ~ **F-03** | · | → block ~ **F-14** | · | · | · | (→ block) |
| `released` | → block | · ~ | · ~ | → block ~ **F-03** | · | → block ~ **F-14** | · | · | · | (→ block) |
| `accepted` | · ~ | · ~ | · ~ | · ~ | · | · ~ | · | · | · | (·) |
| `measured` | · ~ | · ~ | · ~ | · ~ | · | · ~ | · | · | · | (·) |
| `done` | · ~ | · ~ | · ~ | · ~ | · | · ~ | · | · | · | (·) |
| `blocked.question` | · | → owner | · ~ | → ready ~ | → ready | → ready ~ | → ready | → ready ~ **F-04** | → ready ~ **F-04** | (·) |
| `blocked.bare` | · | → owner | · ~ | · ~ | → ready ~ | · ~ | → ready ~ | → ready ~ | → ready ~ | (·) |
| `waiting_owner` | · | · | · ~ | · ~ | → ready ~ **F-04** | · ~ | → ready ~ **F-04** | → ready | → ready | (·) |
| `rejected` | · ~ | · ~ | · ~ | · ~ | · | · ~ | · | · | · | (·) |
| `deferred` | · ~ | · ~ | · ~ | · ~ | · | · ~ | · | · | · | (·) |

### Диспетчер: аренда, пропавшие запуски, сторожа, слияние

| Положение | `lease_expired` | `orphan_sweep` | `crash` | `crash_3rd` | `stuck_guard` | `no_commit_guard` | `merge_conflict` | `merge_conflict_last` | `budget_split` |
|---|---|---|---|---|---|---|---|---|---|
| `proposed` | · | · | (·) | (·) | (→ block) | (→ block) | (→ work) | (→ block) | (→ block) |
| `ready` | · | · | (·) | (·) | → block | → block | (→ work) | (→ block) | (→ block) |
| `ready.successor` | · | · | (·) | (·) | → owner | → block | (→ work) | (→ block) | (→ block) |
| `ready.question` | · | · | (·) | (·) | (→ block) | (→ block) | (→ work) | (→ block) | (→ block) |
| `claimed` | → ready | · | (·) | (·) | (→ block) | (→ block) | (→ work) | (→ block) | (→ block) |
| `in_progress.running` | → ready | · | → ready | → block | → block | → block | · | → block | → block |
| `in_progress.orphan` | · | → ready | → ready | → block | → block | → block | · | → block | → block |
| `in_progress.returned` | · | · | → ready | → block | → block | → block | · | → block | → block |
| `in_progress.partial` | · | · | → ready | → block | → block | → block | · | → block | → block |
| `review` | · | · | (·) | (·) | (→ block) | (→ block) | (→ work) | (→ block) | (→ block) |
| `review.pre_merge` | · | · | (·) | (·) | (→ block) | (→ block) | → work | → block | (→ block) |
| `released` | · | · | (·) | (·) | (→ block) | (→ block) | (→ work) | (→ block) | (→ block) |
| `accepted` | · | · | (·) | (·) | (→ block) | (→ block) | (→ work) | (→ block) | (→ block) |
| `measured` | · | · | (·) | (·) | (→ block) | (→ block) | (→ work) | (→ block) | (→ block) |
| `done` | · | · | (·) | (·) | (→ block **F-10**) | (→ block **F-10**) | (→ work **F-10**) | (→ block **F-10**) | (→ block **F-10**) |
| `blocked.question` | · | · | (·) | (·) | (·) | (·) | (→ work **F-10**) | (·) | (·) |
| `blocked.bare` | · | · | (·) | (·) | (·) | (·) | (→ work) | (·) | (·) |
| `waiting_owner` | · | · | (·) | (·) | (→ block) | (→ block) | (→ work **F-10**) | (→ block) | (→ block) |
| `rejected` | · | · | (·) | (·) | (→ block **F-10**) | (→ block **F-10**) | (→ work **F-10**) | (→ block **F-10**) | (→ block **F-10**) |
| `deferred` | · | · | (·) | (·) | (→ block) | (→ block) | (→ work) | (→ block) | (→ block) |

### Ревью

| Положение | `review_pass` | `review_fail` | `review_fail_2nd` | `review_unproven_3rd` | `review_unproven_last` | `review_run_failed_3rd` | `review_phase` |
|---|---|---|---|---|---|---|---|
| `proposed` | (✗) | (✗) | (✗) | (→ work) | (→ block) | (→ block **F-10**) | · |
| `ready` | (✗) | (✗) | (→ block) | (→ work) | (→ block) | (→ block **F-10**) | · |
| `ready.successor` | (✗) | (✗) | (→ block) | (→ work) | (→ block) | (→ block **F-10**) | · |
| `ready.question` | (✗) | (✗) | (→ block) | (→ work) | (→ block) | (→ block) | · |
| `claimed` | (✗) | (→ work) | (✗) | (→ work) | (→ block) | (→ block **F-10**) | · |
| `in_progress.running` | (✗) | (✗) | (→ block) | (·) | (→ block) | (→ block **F-10**) | · |
| `in_progress.orphan` | (✗) | (✗) | (→ block) | (·) | (→ block) | (→ block **F-10**) | · |
| `in_progress.returned` | (✗) | (✗) | (→ block) | (·) | (→ block) | (→ block **F-10**) | · |
| `in_progress.partial` | (✗) | (✗) | (→ block) | (·) | (→ block) | (→ block **F-10**) | · |
| `review` | → acc | → work | → block | → work | → block | → block **F-05** | → acc (1 зап.) |
| `review.pre_merge` | → acc | → work | → block | → work | → block | → block **F-05** | → acc (1 зап.) |
| `released` | → acc | → work | → block | → work | → block | → block **F-05** | → acc (1 зап.) |
| `accepted` | (✗) | (✗) | (✗) | (→ work) | (→ block) | (→ block **F-10**) | · |
| `measured` | (✗) | (✗) | (✗) | (→ work) | (→ block) | (→ block **F-10**) | · |
| `done` | (✗) | (✗) | (✗) | (→ work **F-10**) | (→ block **F-10**) | (→ block **F-10**) | · |
| `blocked.question` | (✗) | (→ work **F-10**) | (✗) | (→ work **F-10**) | (·) | (·) | · |
| `blocked.bare` | (✗) | (→ work) | (✗) | (→ work) | (·) | (·) | · |
| `waiting_owner` | (✗) | (→ work **F-10**) | (✗) | (→ work **F-10**) | (→ block) | (→ block) | · |
| `rejected` | (✗) | (✗) | (✗) | (→ work **F-10**) | (→ block **F-10**) | (→ block **F-10**) | · |
| `deferred` | (✗) | (✗) | (✗) | (→ work) | (→ block) | (→ block **F-10**) | · |

### PO и замер

| Положение | `po_close` | `po_promote` | `po_return` | `po_return_3rd` | `measure_close` | `measure_analyst` |
|---|---|---|---|---|---|---|
| `proposed` | → rej | → ready | · | · | · | · |
| `ready` | → rej | · | · | · | · | · |
| `ready.successor` | → rej | · | · | · | · | · |
| `ready.question` | → rej **F-09** | · | · | · | · | · |
| `claimed` | · | · | · | · | · | · |
| `in_progress.running` | · | · | · | · | · | · |
| `in_progress.orphan` | · | · | · | · | · | · |
| `in_progress.returned` | · | · | · | · | · | · |
| `in_progress.partial` | · | · | · | · | · | · |
| `review` | · | · | · | · | · | · |
| `review.pre_merge` | · | · | · | · | · | · |
| `released` | · | · | · | · | · | · |
| `accepted` | · | · | · | · | → done | → done |
| `measured` | · | · | · | · | · | · |
| `done` | · | · | · | · | · | · |
| `blocked.question` | → rej **F-09** | · | → ready ~ **F-04** | → owner | · | · |
| `blocked.bare` | → rej | · | → ready | → owner | · | · |
| `waiting_owner` | → rej **F-09** | · | · | · | · | · |
| `rejected` | · | · | · | · | · | · |
| `deferred` | → rej | → ready | · | · | · | · |

### Фаза исполнения целиком (запуск разработчика на подставном исполнителе)

| Положение | `execute_done` | `seat_beside_review_lane` | `execute_no_commit` | `execute_question` | `execute_needs_context` | `execute_partial` | `execute_failed` | `execute_killed` | `execute_signalled` | `execute_outage` | `execute_over_budget` | `execute_raises` | `execute_question_again` | `execute_failed_3rd` |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `proposed` | · | · |  |  |  |  |  |  |  |  |  |  |  |  |
| `ready` | → rel (1 зап.) | · | → block (2 зап.) | → block (1 зап.) | → block (1 зап.) | → work (1 зап.) | · (2 зап.) | → work (1 зап.) | · (2 зап.) | · (2 зап.) | → block (1 зап.) | · (1 зап.) ~ | → work (1 зап.) ~ **F-02** | → block (1 зап.) **F-05** |
| `ready.successor` | → owner ~ **F-15** | · | → owner ~ **F-15** | → owner ~ **F-15** | → owner ~ **F-15** | → owner ~ **F-15** | → owner ~ **F-15** | → owner ~ **F-15** | → owner ~ **F-15** | → owner ~ **F-15** | → owner ~ **F-15** | → owner ~ **F-15** | → owner ~ **F-15** | → owner ~ **F-15** |
| `ready.question` | · | · |  |  |  |  |  |  |  |  |  |  |  |  |
| `claimed` | · | · |  |  |  |  |  |  |  |  |  |  |  |  |
| `in_progress.running` | · | · |  |  |  |  |  |  |  |  |  |  |  |  |
| `in_progress.orphan` | → rel (1 зап.) | → ready | → block (2 зап.) | → block (1 зап.) | → block (1 зап.) | · (1 зап.) | → ready (2 зап.) | · (1 зап.) | → ready (2 зап.) | → ready (2 зап.) | → block (1 зап.) | → ready (1 зап.) ~ | · (1 зап.) ~ **F-02** | → block (1 зап.) **F-05** |
| `in_progress.returned` | → rel (1 зап.) | · | → block (2 зап.) | → block (1 зап.) | → block (1 зап.) | · (1 зап.) | → ready (2 зап.) | · (1 зап.) | → ready (2 зап.) | → ready (2 зап.) | → block (1 зап.) | → ready (1 зап.) ~ | · (1 зап.) ~ **F-02** | → block (1 зап.) **F-05** |
| `in_progress.partial` | → rel (1 зап.) | · | → block (2 зап.) | → block (1 зап.) | → block (1 зап.) | · (1 зап.) | → ready (2 зап.) | · (1 зап.) | → ready (2 зап.) | → ready (2 зап.) | → block (1 зап.) | → ready (1 зап.) ~ | · (1 зап.) ~ **F-02** | → block (1 зап.) **F-05** |
| `review` | · | · |  |  |  |  |  |  |  |  |  |  |  |  |
| `review.pre_merge` | · | · |  |  |  |  |  |  |  |  |  |  |  |  |
| `released` | · | · |  |  |  |  |  |  |  |  |  |  |  |  |
| `accepted` | · | · |  |  |  |  |  |  |  |  |  |  |  |  |
| `measured` | · | · |  |  |  |  |  |  |  |  |  |  |  |  |
| `done` | · | · |  |  |  |  |  |  |  |  |  |  |  |  |
| `blocked.question` | · | · |  |  |  |  |  |  |  |  |  |  |  |  |
| `blocked.bare` | · | · |  |  |  |  |  |  |  |  |  |  |  |  |
| `waiting_owner` | · | · |  |  |  |  |  |  |  |  |  |  |  |  |
| `rejected` | · | · |  |  |  |  |  |  |  |  |  |  |  |  |
| `deferred` | · | · |  |  |  |  |  |  |  |  |  |  |  |  |

## Находки

Каждая находка — красный тест с пометкой «ожидаемо падает» (`xfail`, строгий): исправление ядра делает его зелёным, набор это замечает и требует убрать находку из правил и пересобрать таблицу.

### F-02. Роль повторяет уже отвеченный вопрос: задача не уходит в ожидание и запускается каждый цикл

- Тяжесть: высокая. Инварианты: L11. Пар в таблице: 4. Тест: `test_finding[F-02]`.
- Шаги: Роль вернула вопрос, PO ответил, задача пошла в работу. В следующем запуске (в пределах 72 часов) роль возвращает тот же вопрос слово в слово.
- Что происходит: `store.ask` находит такой же отвеченный вопрос и возвращает его: новый вопрос не открыт, задача не переведена в blocked. Она остаётся in_progress с итогом «нужны данные», следующий цикл возвращает её в ready как «запуск пропал» и запускает снова. На наборе игры такой итог не считается неудачей, счётчик застревания не растёт: запуск повторяется каждый цикл без предела.
- Что должно: Повтор отвеченного вопроса открывает новый вопрос PO («ответ не помог») и ставит задачу в ожидание; после второго повтора вопрос уходит владельцу.
- Вероятность на живой команде: Средняя: нужен дословный повтор. Текст вопроса при `needs_context` собирает диспетчер из списка `missing`, поэтому одинаковый список даёт одинаковый текст.
- Ночь 27–28.11: В разборах ночи не найдено.

### F-01. Отказ `team task move` — исключение с трассировкой, а не код возврата со строкой

- Тяжесть: средняя. Инварианты: L4. Пар в таблице: 180. Тест: `test_finding[F-01]`.
- Шаги: `team task <продукт> move --id T --to ready` для задачи, которая уже в ready (или любой другой переход не из таблицы `TRANSITIONS`).
- Что происходит: `store.transition` бросает `ValueError: T: ready → ready is not allowed`, `cli.main` ничего не ловит: оператор видит трассировку Python и код возврата 1. Так кончаются 173 из 247 пар «положение × move»; только перевод в review без слитого коммита с пачки 2 отказывает кодом 2 и строкой.
- Что должно: Код возврата 2 и одна строка: какой переход запрошен, какие разрешены из этого состояния, и что для смены приоритета есть `prio`.
- Вероятность на живой команде: Высокая: любой ручной перевод «на всякий случай».
- Ночь 27–28.11: Да: «ready → ready is not allowed» при попытке поднять приоритет через `move` (27.11, из-за этого появился `team task prio`).

### F-03. Задача встаёт на вопросе, открытом от другой задачи: её нет в `blocks`, ответ её не двигает

- Тяжесть: средняя. Инварианты: L3, L7, L8. Пар в таблице: 9. Тест: `test_finding[F-03]`.
- Шаги: Задача А спросила PO «где текст OBS-1?». Пока вопрос открыт, задача Б задаёт тот же вопрос.
- Что происходит: Б переходит в blocked с `blocked_by` на вопрос А, но в `blocks` этого вопроса Б не попадает. Ответ PO возвращает в работу только А. Б остаётся в blocked с отвеченным вопросом; открытого вопроса к ней нет.
- Что должно: Повтор открытого вопроса от другой задачи добавляет эту задачу в `blocks`; ответ двигает все задачи, которые ждали вопрос.
- Вероятность на живой команде: Низкая или средняя: две задачи одной серии, которым не хватает одного и того же документа.
- Ночь 27–28.11: В разборах ночи не найдено.

### F-04. Ответ на один вопрос снимает ожидание другого, ещё открытого

- Тяжесть: средняя. Инварианты: L8. Пар в таблице: 5. Тест: `test_finding[F-04]`.
- Шаги: Задача ждёт владельца (вопрос владельцу открыт). К ней же привязан вопрос PO; PO на него отвечает. Зеркально: задача ждёт PO, заместитель или владелец отвечает на другой её вопрос. Третий вариант: PO возвращает задачу через `return_tasks`, не отвечая на её вопрос.
- Что происходит: `store.answer` возвращает в ready каждую задачу из `blocks` вопроса и стирает `blocked_by`, не глядя, какого вопроса задача ждала. Задача уходит в работу, вопрос владельцу остаётся открытым и уже ничего не держит.
- Что должно: Задача уходит из ожидания, когда закрыты все вопросы, которые её держат; ответ на один из них это отмечает, но задачу не запускает.
- Вероятность на живой команде: Средняя: карточка PO прямо велит выносить вопрос владельцу отдельным вопросом с `task_id` при своём открытом вопросе.
- Ночь 27–28.11: Прямо не найдено. Рядом: 28.11 06:58 оператор ответил на Q-0290 вместо PO, и T-0779 вернулась в ready.

### F-05. Диспетчер ставит задачу в blocked без вопроса и адресата

- Тяжесть: средняя. Инварианты: L3, L7. Пар в таблице: 7. Тест: `test_finding[F-05]`.
- Шаги: Запуск роли трижды кончился без ответа; или запуск ревью трижды не дал вердикта после исчерпанных попыток среды. По коду так же: сбой слияния или отправки, нет репозитория, неизвестная роль, тесты документа геймдизайнера упали дважды, не настроены каналы, сбой PR.
- Что происходит: Задача переходит в blocked с записью в истории. Вопрос не задаётся, `blocked_by` пуст. Двигать её некому. При `review_exit` PO увидит её в списке «стоят без движения» через два часа; без выключателя не увидит никогда.
- Что должно: Каждый переход диспетчера в blocked открывает вопрос, привязанный к задаче, с адресатом (PO или владелец), либо возвращает задачу в ready с отсрочкой.
- Вероятность на живой команде: Высокая: это обычные сбои среды. В аудите 27.11 записано как З2, не закрыто.
- Ночь 27–28.11: Задачи в blocked после частичных итогов получали вопрос PO (T-0779). Случая blocked без вопроса в разборах ночи нет; три таких случая 22–25.11 (T-0119, T-0201, T-0313) закрыты выключателем `review_exit` только для отказа ревью.

### F-11. Исключение в коде диспетчера на одной задаче закрывает пополнение мест для всех

- Тяжесть: средняя. Инварианты: L5. Тест: `test_one_task_that_raises_does_not_close_refill_for_the_other_seats`.
- Шаги: В цикле с пополнением мест код диспетчера бросает исключение на задаче дизайнера (например, ошибка git в её рабочей копии). У разработчиков пять готовых задач на три места.
- Что происходит: `is_outage(None, …)` считает исключение отказом сервиса и закрывает пополнение для всех мест. Две задачи разработчика остаются в ready до следующего цикла, фаза помечена ошибкой.
- Что должно: Сбой на одной задаче закрывает пополнение только после `REFILL_FAILURES_MAX` таких сбоев, как собственная неудача запуска.
- Вероятность на живой команде: Средняя: исключения в дорожках случались (27.11, T-0767).
- Ночь 27–28.11: Тот же класс, что закрытие пополнения после убитых запусков 27.11 23:52 (исправлено в PR 565 только для сигналов).

### F-15. Задача-замена уходит владельцу как застрявшая до первого запуска: она наследует неудачи цепочки

- Тяжесть: средняя. Инварианты: L12. Пар в таблице: 13. Тест: `test_finding[F-15]`.
- Шаги: Первая задача цели провалилась три раза. Вторая её продолжила (`continues`) и ушла владельцу: «stuck again after a replan». Владелец ответил. PO закрыл вторую как разделённую и завёл третью с `continues` на вторую. Третья стоит в ready и ни разу не запускалась.
- Что происходит: `guard_replan` считает неудачи по всей цепочке (`replan.chain_failures`). `replan.chain` останавливается только на предшественнице с `replan.state` done или owner, а у закрытой второй задачи состояние осталось exhausted: в owner оно переходит лишь при её следующем запуске, которого не было. Третья задача получает три чужие неудачи, `replanned_before` истинно, и она уходит в waiting_owner с вопросом владельцу до первого запуска. Так кончаются все 13 пар «замена × фаза исполнения».
- Что должно: Счёт неудач цепочки останавливается на предшественнице, по вопросу о застревании которой уже ответили, и на предшественнице, закрытой PO с заменой. Задача без собственных неудач запускается хотя бы раз; правило «один круг перепланирования, потом владелец» (решение владельца 11.11) остаётся для неудач, случившихся после ответа.
- Вероятность на живой команде: Высокая для застрявших целей: разделить задачу после ответа владельца — обычный ход PO.
- Ночь 27–28.11: Да, на живой игре 28.11 около 21:1x UTC: T-0871 → T-0888 → T-0916; T-0916 ушла в waiting_owner, не запустившись ни разу. Оператор обошёл ответом на вопрос.

### F-06. Оператор переводит задачу в положение без выхода: claimed, measured, blocked и waiting_owner без вопроса, in_progress при открытом вопросе

- Тяжесть: низкая. Инварианты: L3, L7, L8. Пар в таблице: 82. Тест: `test_finding[F-06]`.
- Шаги: `team task move --to claimed` для задачи в ready; `--to measured` для accepted; `--to blocked` или `--to waiting_owner` из ready, in_progress, released; `--to in_progress` для задачи с открытым вопросом. Все эти переходы таблица разрешает без `--force`.
- Что происходит: claimed без аренды и номера запуска никто не освобождает; из measured нет выхода; blocked и waiting_owner получаются без вопроса; in_progress при открытом вопросе запускается без ответа. С `--force` доступно любое положение из любого.
- Что должно: Служебные положения диспетчера (claimed, in_progress, measured) оператору недоступны; перевод в blocked или waiting_owner требует текста вопроса и открывает его.
- Вероятность на живой команде: Низкая: нужна ошибка оператора. Но после неё задача стоит молча.
- Ночь 27–28.11: Рядом: pokerbr К1 (`move --force` в review без слияния) и К8 (задачу, которую оператор вёл руками, машина ревьюила).

### F-07. measured — положение без выхода: задачу, оставшуюся в нём, никто не закрывает

- Тяжесть: низкая. Инварианты: L3. Тест: `test_no_situation_is_a_dead_end_by_itself`.
- Шаги: Задача оказалась в measured: процесс умер между двумя переходами `accepted → measured → done` в `measure_with_analyst`, или оператор перевёл её руками.
- Что происходит: Ни одна фаза не смотрит на задачи в measured. Для зависимых задач она выполнена, но сама остаётся открытой навсегда.
- Что должно: Фаза замера закрывает задачу, найденную в measured; либо положение убирается, раз оно живёт один миг.
- Вероятность на живой команде: Низкая.
- Ночь 27–28.11: Не найдено.

### F-08. После ручного перевода запущенной задачи остаётся её аренда

- Тяжесть: низкая. Инварианты: L2. Пар в таблице: 11. Тест: `test_finding[F-08]`.
- Шаги: Оператор переводит задачу, за которой числится живая аренда (claimed или in_progress), в review, released, accepted, measured или proposed.
- Что происходит: `store.transition` снимает аренду только при переходе в ready, blocked, waiting_owner, deferred, done, rejected. Аренда остаётся до двух часов; если ревью вернёт задачу в работу раньше, место не сможет её взять и промолчит.
- Что должно: Аренда снимается при любом переходе из claimed и in_progress, кроме перехода между ними.
- Вероятность на живой команде: Низкая: ход цикла закрыт отметкой дорожки, остаётся случай после упавшего цикла.
- Ночь 27–28.11: Не найдено.

### F-09. Закрытие задачи оставляет её вопросы открытыми

- Тяжесть: низкая. Инварианты: L10. Пар в таблице: 12. Тест: `test_finding[F-09]`.
- Шаги: PO закрывает через `close_tasks` задачу, которая ждёт ответа на вопрос (в том числе вопрос владельцу); или оператор переводит её в rejected или done.
- Что происходит: Задача закрыта, вопрос остаётся открытым. При `owner_ping` владелец получает или продолжает видеть вопрос о закрытой задаче; ответ на него ничего не двигает.
- Что должно: Закрытие задачи закрывает её открытые вопросы с пометкой «задача закрыта».
- Вероятность на живой команде: Средняя: PO закрывает стоящие задачи регулярно.
- Ночь 27–28.11: Не найдено как отдельный случай.

### F-10. Функции перехода не смотрят на исходное состояние: почти всё идёт через `force=True`

- Тяжесть: низкая. Инварианты: L3, L7, L8, L9. Пар в таблице: 33. Тест: `test_finding[F-10]`.
- Шаги: Вердикт ревью, сторож застревания, конфликт слияния или предел расхода применяются к задаче не в том состоянии, которого ждёт вызывающий код (например, к закрытой).
- Что происходит: Функции делают `transition(..., force=True)` и не смотрят на исходное состояние: закрытая задача возвращается в blocked или ready. Сейчас этого не случается, потому что состояние проверяет вызывающий код.
- Что должно: Функция перехода сама проверяет, из каких состояний она применима, и отказывает событием в журнале.
- Вероятность на живой команде: Сейчас недостижимо; станет достижимо при любой новой гонке между дорожками. В аудите 27.11 это пункт «почти все переходы идут через force».
- Ночь 27–28.11: Нет.

### F-12. Роль и тип задачи не сверяются при создании: роль вне списка исполнителей и несуществующий тип принимаются

- Тяжесть: низкая. Инварианты: L6. Тест: `test_a_role_and_type_that_cannot_be_executed_are_refused_at_creation`.
- Шаги: PO создаёт задачу с ролью, которой нет среди исполнителей (reviewer); PO или оператор создаёт задачу с несуществующим типом.
- Что происходит: Задача создаётся. Неизвестная роль обнаруживается при запуске (blocked «unknown role» без вопроса) или наблюдением «нет места». Неизвестный тип молча становится feature; тип check код проверяет в `exec_developer`, но создать его нельзя. Часть про tester закрыта PR 599 за выключателем `cycle.guards.tester_load_only`: задача тестировщика не типа load встаёт с вопросом PO; на настройках по умолчанию она по-прежнему уходит в нагрузочный прогон.
- Что должно: Создание отказывает, если роли нет в списке исполнителей или типа нет в списке типов; тип check либо входит в список, либо убирается из кода.
- Вероятность на живой команде: Низкая или средняя: PO пишет роль и тип свободно, CLI роль уже проверяет.
- Ночь 27–28.11: По постановке задачи: задача с ролью tester молча исполнялась как нагрузочный прогон; эту часть закрыл PR 599. В пяти разборах ночи случая я не нашёл.

### F-13. `team task move` и `team answer` с несуществующим номером падают с трассировкой

- Тяжесть: низкая. Инварианты: L4. Тест: `test_an_unknown_id_is_refused_without_a_traceback`.
- Шаги: `team task move --id T-9999 --to ready`; `team answer <продукт> Q-9999 --text …`.
- Что происходит: `KeyError` и `FileNotFoundError` с трассировкой.
- Что должно: Код возврата 2 и строка «нет такой задачи» / «нет такого вопроса», как уже делают `prio`, `take`, `give`.
- Вероятность на живой команде: Средняя: опечатка в номере.
- Ночь 27–28.11: Не найдено.

### F-14. Ответ не-владельца на вопрос, заданный задачей второй раз, не возвращает её: задача стоит с отвеченным вопросом

- Тяжесть: низкая. Инварианты: L3, L7, L8. Пар в таблице: 9. Тест: `test_finding[F-14]`.
- Шаги: Задача спросила PO, получила ответ, поработала. Позже 72 часов она задаёт тот же вопрос; PO (или заместитель) отвечает снова.
- Что происходит: `store.answer` видит два одинаковых вопроса этой задачи и не возвращает её (`task.restart_suppressed`). Вопрос отвечен, задача остаётся в blocked или waiting_owner без открытого вопроса.
- Что должно: Подавленный перезапуск открывает вопрос владельцу, привязанный к задаче, или оставляет исходный вопрос открытым.
- Вероятность на живой команде: Низкая: нужен дословный повтор через трое суток.
- Ночь 27–28.11: Не найдено. В аудите 27.11 это З6.

## Намерение неизвестно: решить владельцу или сессии ядра

- **Q1** (владелец). Что разрешает `team task move --force`? Сейчас всё: закрытая задача возвращается в работу, задача принимается без слияния и ревью (pokerbr К1), в accepted попадает задача без `accepted_at`.
- **Q2** (сессия ядра). Должны ли claimed, in_progress, measured быть доступны оператору без `--force`? Таблица переходов их разрешает, а выхода из них руками нет.
- **Q3** (владелец). Вопрос владельцу по слитой или принятой задаче (released, review, accepted) её не останавливает: ревью, приёмка и закрытие идут своим ходом. Так и надо, или такая задача должна ждать ответа?
- **Q4** (владелец). Ожидание «до приёмки задачи X» в ответе PO появилось в пачке 2 (`wait_for`, выключатель `cycle.dependencies.in_answers`, по умолчанию выключен). Пока он выключен, PO может отложить задачу только по часам (`not_before`). Включать ли его на игре?
- **Q5** (сессия ядра). Частичный итог дважды подряд ведёт в blocked с вопросом PO, какой бы ни была причина. Если причина в окружении (очередь тестов отказала), виновата не задача. Различать ли причину частичного итога?
- **Q6** (сессия ядра). Зависимость в blocked, deferred, proposed или waiting_owner: зависимая задача молча ждёт (в аудите 27.11 это З4, оставлено намеренно). Нужен ли срок, после которого о ней говорят PO?
- **Q7** (владелец). deferred: выйти можно только через `promote_tasks` PO или руками оператора; поле `return_condition` никто не читает. Кто и когда возвращает отложенное?
- **Q8** (сессия ядра). Исключение в коде диспетчера считается отказом сервиса (`is_outage(None)`), как и запуск, который не стартовал. Задумано ли, что оно закрывает пополнение для всех мест (F-11)?

Сюда же относятся все клетки с пометкой `~`: по ним в коде нет ни правила, ни комментария, ни теста.

## Известное только на настройках по умолчанию

- L3, события `review_*`: ревью сдалось: вопрос PO не привязан к задаче (аудит 27.11, З1). Закрывает `cycle.escalation.review_exit`.
- L7, события `review_*`: то же. Закрывает `cycle.escalation.review_exit`.
- L3, события `*`: задача за пропавшим запуском остаётся in_progress (аудит 27.11, З3). Закрывает `cycle.guards.crash_release`.
- L3, события `*`: то же для claimed. Закрывает `cycle.guards.crash_release`.

## Проверка на ночных дефектах

Исправление отменялось на копии репозитория, после чего запускался `tests/test_lifecycle_table.py`.

| Дефект | Что отменено | Что покраснело |
|---|---|---|
| Мёртвая зависимость после `accepted → done` (до PR 572) | `proven()` возвращает False | 179 красных: все пары положений accepted, measured, done (столбец «для зависимой» стал «dead: … without a usable result») и `test_a_task_accepted_or_merged_is_a_met_dependency…` на двух наборах |
| Место берёт задачу, которую держит дорожка ревью (до PR 565) | проверка `lanes.busy` в `seat_lane` снята | 19 красных: все пары события `seat_beside_review_lane` (в клетке появляется `RuntimeError`) |
| Замена уходит владельцу до первого запуска (живая игра 28.11, T-0916; не исправлено) | — | положение `ready.successor` и находка F-15: 13 пар фазы исполнения нарушают L12 |
| Убитый сигналом запуск закрывает пополнение (до PR 565) | проверка `SIGNALLED_RE` в `is_outage` снята | 5 красных: четыре пары `execute_signalled` (в клетке появляется событие `flow.refill_closed`) и `test_a_run_another_process_killed…` |

## Что перебором не покрыто

- Режим `repo.mode: pr` (`release_as_pull_request`, `check_pull_requests`): задача уходит в waiting_owner со ссылкой на PR, без вопроса владельцу.
- Исход выкладки после слияния (`_deploy_outcome`, пакетная выкладка).
- Собственные пути исполнения маркетолога, аналитика, геймдизайнера и тестировщика: перебор идёт на пути разработчика; для остальных ролей проверено только, какой путь выбирается.
- Перепланирование застрявшей цели дальше первого шага (пробы, `settle_replans`, `apply_replans`).
- PO: `ready_tasks`, `edit_tasks`, `reprioritize`, склейка дублей — это создание и правка, а не переход.
- Гонки двух процессов на одном хранилище (их держит `Store.lock` и отметка дорожки; здесь проверена только отметка).

## Как обновлять

1. Поведение пары изменилось намеренно: `python3 tests/lifecycle_model.py --write`, прочитать разницу в `tests/task_lifecycle.yaml`, затем `--doc`. Обе правки идут тем же PR, что и правка ядра.
2. Находка исправлена: её тест `test_finding[F-NN]` начнёт проходить и уронит набор. Убрать находку из `findings` и `details` в правилах, пересобрать таблицу и документ.
3. Новое событие или положение: добавить в `EVENTS` или `SITUATIONS`, пересобрать. Нарушение инварианта без находки роняет `test_every_broken_invariant_belongs_to_a_finding`: его надо разобрать и записать в правила.
4. Посмотреть одну пару: `python3 tests/lifecycle_model.py --show 'released × review_*'`.
