# <img src="favicon.png" alt="" width="32" height="32"> factory

[![Tests][tests-badge]][tests-runs]
[![PR Agent][review-badge]][review-runs]
[![Versión][version-badge]][releases]
[![Último commit][commit-badge]][commits]

[tests-badge]: https://github.com/victormarcias/factory/actions/workflows/tests.yml/badge.svg?branch=develop
[tests-runs]: https://github.com/victormarcias/factory/actions/workflows/tests.yml
[review-badge]: https://github.com/victormarcias/factory/actions/workflows/pr_agent.yml/badge.svg?event=pull_request
[review-runs]: https://github.com/victormarcias/factory/actions/workflows/pr_agent.yml
[version-badge]: https://img.shields.io/github/v/release/victormarcias/factory?label=versi%C3%B3n
[releases]: https://github.com/victormarcias/factory/releases
[commit-badge]: https://img.shields.io/github/last-commit/victormarcias/factory/develop?label=%C3%BAltimo%20commit
[commits]: https://github.com/victormarcias/factory/commits/develop

[English](README.md)

Convierte un ticket en un pull request revisado, con tres agentes.

![Flujo desde el ticket hasta el pull request revisado](docs/flow.svg)

1. El analyst lee el ticket y el repo, y escribe una spec: criterios de
   aceptación, modo y los comandos que verifican el trabajo.
2. El usuario responde en el chat las preguntas abiertas de la spec, pide
   cambios o la abandona. Una spec sin preguntas se aprueba sola.
3. El worker la implementa en una rama `feature/<ticket>`. Cuando lo frena algo
   que solo el usuario puede resolver, la corrida se pausa y pregunta.
4. Los checks corren los comandos de la spec, los que GitHub va a correr en el
   pull request y el hook de commit. Una falla vuelve al worker sin llamar al
   reviewer.
5. Pre-Review: el reviewer le da una ojeada rápida al diff, solo por problemas
   graves. Uno vuelve al worker.
6. El cambio se commitea, se pushea y se abre como pull request.
7. Code Review: la factory espera la review del pull request, atiende cada
   hallazgo y pushea la corrección, en 2 vueltas como máximo. La segunda vuelta
   solo verifica.
8. Approval: el usuario revisa el pull request y lo mergea.

El trabajo abandonado va a un stash de Git.

## Checks de GitHub

La factory corre los pasos `run` de los workflows que arrancan con
`pull_request`, en orden y cada uno en su carpeta, antes de abrir el pull
request. Lee los workflows de la rama base, así el cambio no puede editar sus
propios checks. Las herramientas que usan tienen que estar instaladas.

Deja afuera lo que solo puede correr GitHub: los pasos `uses`, y los que tienen
una condición, variables, otro shell o una expresión `${{ }}`. También deja
afuera los pasos con `continue-on-error` y los workflows que filtran sus pull
requests.

## Dashboard

Desde `start` hasta que termina la corrida, el programa sirve una página en
`http://localhost:8001`, imprime su URL y la abre en el navegador. Un puerto
ocupado frena la corrida antes de que empiece nada.

- El encabezado muestra el ticket, con un link a él, el título de la spec y un
  resumen de una oración.
- Las etapas Spec, Build, Checks, Pre-Review, Code Review y Approval filtran
  los pasos. Pre-Review dice `local`, y Code Review `GitHub`. En la última, el
  pull request espera al usuario, con links a él y al ticket.
- Cuando la corrida vuelve a una etapa anterior, una flecha por debajo de las
  cajas va de la etapa que se trabó a la etapa donde retomó la corrida. Hay una
  por cada recorrido, y queda hasta que termina la corrida. Mientras la corrida
  está en la etapa a la que acaba de volver, una luz recorre esa flecha.
- Cada paso tiene su hora y cuánto tardó desde el paso anterior, en segundos o
  minutos. El primer paso y las decisiones del usuario no tienen duración.
- Un paso se abre para mostrar su descripción: la spec, los archivos que tocó
  una iteración, por qué empezó, qué cambió en ella o qué pasó. Lo que está
  entre backticks se ve como código, salvo en los cambios de una iteración y en
  una respuesta rechazada.
- Cada review de Code Review dice su vuelta, como en `Review 1 of 2`. Sus pasos,
  y los de Pre-Review, muestran qué revisa la review.
- Al lado del estado, el encabezado muestra la iteración de la corrida, como en
  `delivered · 2 of 5 iterations`.
- Una línea con el texto `Iteration <n>` separa los pasos de cada iteración de
  los anteriores. Con una etapa elegida, aparece solo entre pasos visibles.
- La página se actualiza sola, y conserva la etapa elegida y los pasos abiertos.
- La etapa Spec muestra el ticket, cada spec que escribió el analyst y cada
  cambio que pidió el usuario. La spec se aprueba en el chat, y la página
  muestra que está esperando.
- Las otras pausas se responden con botones: un worker bloqueado, que puede
  seguir con una nota del usuario, y un paso fallido, que se puede reintentar.
  Las dos se pueden abandonar. Cada pregunta muestra qué pasó, qué cambia y qué
  hace cada opción.
- El link "PR" abre el pull request en `linear.review`.
- Cae confeti cuando el pull request está listo para revisar.

El servidor acepta respuestas solo de su propia página y de la línea de
comandos.

## Logs

Una corrida que termina como `delivered`, `unresolved` o `abandoned` deja su log
en `data/<ticket>-factory-log.json`: el estado que muestra la página, con un
número de versión. Una corrida que se cortó sin log lo recibe cuando el ticket
arranca de nuevo. Un log que sigue ahí de una corrida anterior se renombra a
`<ticket>-<number>-factory-log.json`.

`/factory` adjunta el log al ticket cuando termina la corrida, como un adjunto
nuevo, y borra la copia local una vez adjuntado. Un log que queda en `data/`
está pendiente, y el siguiente `/factory <ticket>` lo sube.

## Límite de iteraciones

Una iteración es una pasada del flujo: worker, checks, Pre-Review y, con un pull
request abierto, Code Review. Una corrida tiene 5 como máximo, de principio a
fin. Los checks fallidos, un rechazo de la Pre-Review y los hallazgos de la
review a corregir o comprobar empiezan la siguiente. Un worker bloqueado que
sigue y un paso reintentado quedan en la misma iteración.

Con algo pendiente y sin iteraciones disponibles, la corrida termina como
`unresolved`, con el motivo. No pregunta nada, y el repo vuelve a la rama base.

- Sin un pull request, el trabajo se commitea, se pushea y se abre como un draft
  que dice qué falta. El trabajo que rechaza el hook de commit, o que tiene
  archivos que pueden contener secretos, va a un stash de Git. También va una
  corrida sin cambios.
- Con un pull request, la corrección sin terminar va a un stash de Git, y el
  pull request queda como estaba.
- Con hallazgos de la review a corregir o comprobar, cada uno se responde en el
  pull request como sin corregir o sin comprobar.

## Pre-Review

Antes de abrir el pull request, y antes de pushear cada corrección, el reviewer
mira el diff con esfuerzo bajo. Un problema grave es un criterio de la spec que
no se cumple, un test debilitado o un bug que rompe algo. Con alguno, el cambio
vuelve al worker; sin ninguno, sigue.

## Code Review

En un repo donde un workflow de `.github/workflows/` usa `pr-agent`, la corrida
espera hasta 15 minutos la review del pull request. Una review que falla o que
no llega frena la corrida, y `retry` vuelve a esperar.

Una vuelta es una review, su corrección, los checks, la Pre-Review y el push.
Una corrida atiende `max_review_rounds` vueltas como máximo, 2 por defecto. La
primera review mira todo el cambio. En cada push,
[el workflow](.github/workflows/pr_agent.yml) le pide a PR Agent que diga si los
hallazgos anteriores se corrigieron, y que reporte como nuevos solo los bugs que
metió la corrección.

El esfuerzo de la review es `low`. Para pedir `high`, se agrega la label
`Review effort: high` al ticket antes de `/factory`, o se pasa
`--review-effort high` a `start`. La descripción del pull request lleva entonces
la línea `Review effort: high`, que el workflow le pasa a PR Agent en
`config.reasoning_effort`. [Review models](docs/review-models.md) compara los
modelos que pueden escribir la review.

El reviewer clasifica cada hallazgo de la review y dice por qué, según la spec,
el código y las reglas del usuario y del repo.

En la primera review se corrige todo hallazgo correcto. Desde la segunda, solo
se corrigen los bugs, los problemas de seguridad y los criterios de la spec que
no se cumplen. Cualquier otro hallazgo correcto es menor.

| Hallazgo                         | Qué pasa                       |
| -------------------------------- | ------------------------------ |
| Correcto                         | El worker lo corrige           |
| Correcto, pero menor             | No se corrige                  |
| Correcto, pero cambia la spec    | Vuelve al analyst              |
| Correcto, pero pide una decisión | Va a un ticket nuevo           |
| Correcto, pero es anterior al PR | Va a un ticket nuevo           |
| Estilo que ninguna regla pide    | Se descarta                    |
| Falso                            | Se descarta                    |
| No se puede saber leyendo        | El worker intenta reproducirlo |

Una decisión nueva es una de arquitectura. Para reproducir un hallazgo, el
worker escribe un test, y lo corrige si el test falla.

- Desde la segunda review, un hallazgo vuelve al analyst, va a un ticket nuevo o
  se intenta reproducir solo cuando es un bug, un problema de seguridad o un
  criterio que no se cumple. Uno menor que pide una decisión nueva o es anterior
  al PR es menor. Un hallazgo menor no gasta iteraciones ni abre un ticket.
- Un hallazgo que cambia la spec empieza una iteración en el analyst, que
  actualiza la spec para el mismo pull request. La corrida se pausa por el
  usuario solo cuando la spec nueva tiene preguntas abiertas o comandos nuevos.
- Un test que reproduce un hallazgo se queda con su corrección. Uno que pasa se
  borra. Cuando no se reproduce ningún hallazgo y no hay nada más que corregir,
  la corrida termina sin un commit nuevo.
- Una corrección pasa por los checks y la Pre-Review, y se pushea al mismo pull
  request. Mientras quedan vueltas, la corrida espera la review del commit
  nuevo.
- La corrida termina como `delivered` cuando una review no deja nada que
  corregir o comprobar, o una vez que la corrección de la última vuelta está
  pusheada y sus hallazgos respondidos. No espera otra review.
- Un hallazgo para un ticket es un hecho `new_ticket`, y la corrida sigue.
  `/factory` crea el ticket, relacionado con el de la corrida.
- Desde la segunda review, un hallazgo que repite uno que quedó sin corregir
  recibe la misma respuesta.
- Los hallazgos de una review sobre el mismo problema se atienden una sola vez:
  el worker lo recibe una vez, se pide un ticket como máximo y cada hallazgo
  recibe la misma respuesta.
- Abandonar deja abierto el pull request y guarda en un stash la corrección sin
  terminar.

Cada hallazgo se responde en su propio thread. Uno sin thread, de la review
principal, se responde en un comentario nuevo que lo cita.

| Hallazgo        | Respuesta                                | Thread   |
| --------------- | ---------------------------------------- | -------- |
| Corregido       | El commit que lo corrige                 | Resuelto |
| Descartado      | Por qué                                  | Abierto  |
| Menor           | Que es correcto, y por qué no se corrige | Abierto  |
| Para un ticket  | Por qué no se corrige acá                | Abierto  |
| No reproducido  | Qué se probó                             | Abierto  |
| Sin iteraciones | Que queda sin corregir o sin comprobar   | Abierto  |

## Modos

| Modo        | Dónde                                      | Checks                    |
| ----------- | ------------------------------------------ | ------------------------- |
| `project`   | El repo del ticket                         | Sus tests, linter y build |
| `prototype` | Una carpeta nueva en el repo de prototipos | Uno o dos comandos        |

## Instalación

Necesita [uv](https://docs.astral.sh/uv/), la
[CLI de GitHub](https://cli.github.com/) y la CLI del agente de código, las dos
con la sesión iniciada. El sandbox viene incluido en macOS; Linux necesita
`bubblewrap` y `socat`.

```bash
# Carpeta que contiene los repos.
export PROJECTS_ROOT="<folder>"
cp config.example.toml config.toml
uv sync
mkdir -p ~/.claude/skills
ln -s "$PWD/.claude/skills/factory" ~/.claude/skills/factory
```

## Uso

`/factory <ticket>` en el agente de código corre todo, en una sesión con el
conector del tracker. La línea de comandos hace lo mismo sin el tracker:

```bash
uv run factory start DEV-12 --repo my-app --file ticket.md
uv run factory status DEV-12
```

`start` sirve el dashboard y sigue corriendo hasta que termina la corrida.
Cuando la spec está escrita, `status` la muestra y `resume` la responde desde
otra terminal:

```bash
uv run factory resume DEV-12 revise --note "Leave the API out"
uv run factory resume DEV-12 approve
```

Cada `resume` le manda su respuesta a `start` y termina. Las pausas siguientes
se responden en el dashboard. En una corrida cuyo proceso ya no está vivo,
`resume` y `retry` la responden, vuelven a servir el dashboard y siguen
corriendo hasta que termina:

```bash
uv run factory resume DEV-12 continue --note "Leave that file out"
uv run factory resume DEV-12 abandon
uv run factory retry DEV-12
```

`log` abre en el navegador el dashboard de una corrida pasada, para leerlo. Toma
la corrida del historial local, o de un archivo de log con `--file`, y deja la
página en `data/`. `/factory log <ticket>` lo hace con el log del ticket:

```bash
uv run factory log DEV-12
uv run factory log DEV-12 --file DEV-12-factory-log.json
```

`stdout` tiene una línea JSON por cada hecho de la corrida, a medida que pasa:
spec escrita, spec aprobada, freno, decisión, pull request, ticket nuevo y el
motivo de cada iteración rechazada. La última línea es el resultado. El progreso
va a `stderr`.

`list_price_usd` es lo que costarían las llamadas a los agentes al precio de
lista de la API.

## Límites

- El repo no puede tener cambios sin commitear, y queda en la rama de la factory
  hasta que termina la corrida. Trabaja una corrida a la vez, y una que espera
  la aprobación de su spec cuenta como trabajando.
- La rama sale de la copia remota de la rama en la que está el checkout, que
  tiene que ser `develop` en un repo que la tenga. El pull request va a ella.
- El worker corre cualquier comando sin preguntar, dentro del sandbox del
  sistema operativo. Escribe solo en el repo y en una carpeta temporal, nunca en
  `.git`. No puede leer archivos `.env`, claves ni credenciales de GitHub, y se
  conecta solo a los `allowed_domains` de `config.toml`.
- El worker cambia `.claude/skills/` del repo solo cuando un criterio de la spec
  aprobada nombra esa ruta. El permiso alcanza toda la carpeta, solo con las
  herramientas Edit y Write: los comandos del sandbox no escriben ahí.
- Los checks corren fuera del sandbox: el código que escribió el worker tiene
  los permisos del usuario.

## Desarrollo

```bash
./run-tests.sh
# Prueba el sandbox con el agente real, y gasta su cuota.
./run-agent-tests.sh
```
