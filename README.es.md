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
3. El worker la implementa en una rama `feature/<ticket>` de un clon del repo,
   corriendo cualquier comando dentro de un sandbox. Cuando lo frena algo que
   solo el usuario puede resolver, la corrida se pausa y pregunta.
4. Los checks corren, en el clon, los comandos de la spec, los que GitHub va a
   correr en el pull request y el hook de commit. Una falla vuelve al worker sin
   llamar al reviewer.
5. El reviewer compara el diff con cada criterio, y rechaza los tests
   debilitados. También elige el esfuerzo de la review de PR Agent.
6. El cambio se commitea, se pushea y se abre como pull request. La factory
   espera su review, atiende cada hallazgo y espera la review de cada
   corrección, hasta que no queda nada por corregir.
7. Ready for Approval: el usuario revisa el pull request y lo mergea.

El trabajo abandonado va a un stash de Git del repo.

## Clon

Cada corrida trabaja en su propio clon, en `data/clones/`, y nunca toca el
checkout del repo: puede tener cualquier rama y cambios sin commitear. El clon
se crea antes de escribir la spec, y todos los agentes lo leen.

- Tiene el mismo `origin`, autor y hooks que el repo. Los archivos ignorados no
  están: las dependencias se instalan en el clon, y los secretos quedan afuera.
- La rama sale de `origin/develop` en un repo que la tiene, y de la rama por
  defecto de `origin` en el resto. El pull request va a esa base. Nunca se reusa
  una rama que el repo o `origin` ya tienen.
- La factory commitea en el clon, trae la rama al repo y la pushea desde ahí.
  Una rama local que está en el checkout, o que tiene commits propios, queda
  como está: pushea el clon, el commit queda en `origin/<branch>`, y la corrida
  lo avisa.
- El clon se borra cuando la corrida termina y su trabajo está en el repo. Una
  corrida frenada o en pausa lo conserva.

## Sandbox

Todo comando de shell del worker corre sin preguntar, dentro del sandbox del
sistema operativo, y ningún comando puede salir de él. Una corrida no arranca
sin uno.

- Los comandos y las herramientas de archivos escriben solo en el clon y en
  carpetas temporales, nunca en `.git`. Las cachés de npm, uv y pip son
  temporales.
- No pueden leer los archivos `.env` ni `.cv-secret`, `~/.ssh`, `~/.aws`,
  `~/.gnupg` ni las credenciales de GitHub.
- La red llega solo a los dominios de `allowed_domains` en `config.toml`.
  `config.example.toml` trae los registros de paquetes de npm y Python.
- El analyst y el reviewer solo leen.

Los agentes y los comandos del worker reciben estas variables del usuario, y
ninguna otra del usuario les llega:

- `PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, `TERM` y `TZ`.
- `TMPDIR`, `TMP` y `TEMP`.
- `LANG`, `LANGUAGE`, `LC_ALL`, `LC_COLLATE`, `LC_CTYPE`, `LC_MESSAGES`,
  `LC_MONETARY`, `LC_NUMERIC` y `LC_TIME`.
- `CLAUDE_CONFIG_DIR`, `CLAUDE_CODE_OAUTH_TOKEN` y `NODE_EXTRA_CA_CERTS`, para
  la CLI del agente.

El worker recibe además las variables de sus cachés.

El sandbox cubre solo al worker. Los checks corren los comandos de la spec, los
pasos de los workflows y el hook de commit fuera de él, con los permisos y el
entorno del usuario, y ejecutan el código que escribió el worker.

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
- Las etapas Spec, Worker, Checks, Reviewer y Ready for Approval filtran los
  pasos. En la última, el pull request espera al usuario, con links a él y al
  ticket. Cada paso tiene su hora. Los que tienen detalle se abren para
  mostrarlo: la spec, los archivos que tocó una iteración, por qué empezó y qué
  cambió en ella.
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

Una iteración es una pasada del flujo: worker, checks, reviewer y, con un pull
request abierto, su review. Una corrida tiene 5 como máximo, de principio a fin.
Los checks fallidos, un rechazo del reviewer y los hallazgos de la review a
corregir o comprobar empiezan la siguiente. Un worker bloqueado que sigue y un
paso reintentado quedan en la misma iteración.

Con algo pendiente y sin iteraciones disponibles, la corrida termina como
`unresolved`, con el motivo. No pregunta nada.

- Sin un pull request, el trabajo se commitea, se pushea y se abre como un draft
  que dice qué falta. El trabajo que rechaza el hook de commit, o que tiene
  archivos que pueden contener secretos, va a un stash de Git. También va una
  corrida sin cambios.
- Con un pull request, la corrección sin terminar va a un stash de Git, y el
  pull request queda como estaba.
- Con hallazgos de la review a corregir o comprobar, cada uno se responde en el
  pull request como sin corregir o sin comprobar.

## Review

En un repo donde un workflow de `.github/workflows/` usa `pr-agent`, la corrida
espera hasta 15 minutos la review del pull request. Una review que falla o que
no llega frena la corrida, y `retry` vuelve a esperar.

El esfuerzo que eligió el reviewer, `low` o `high`, va en la descripción del
pull request como `Review effort: <effort>`. El workflow se lo pasa a PR Agent
en `config.reasoning_effort`, como hace
[pr_agent.yml](.github/workflows/pr_agent.yml). Sin esa línea, el esfuerzo es
`low`. [Review models](docs/review-models.md) compara los modelos que pueden
escribir la review.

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
- Una corrección pasa por los checks y el reviewer, y se pushea al mismo pull
  request. La corrida espera la review del commit nuevo y la atiende como la
  primera.
- La corrida termina como `delivered` cuando la última review no deja nada que
  corregir o comprobar.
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

- Trabaja una corrida a la vez, y una que espera la aprobación de su spec cuenta
  como trabajando.
- En el sandbox de macOS, `pip` verifica con sus propios certificados, mediante
  `PIP_USE_DEPRECATED=legacy-certs`.

## Desarrollo

```bash
./run-tests.sh
./run-agent-tests.sh
```

`run-agent-tests.sh` prueba el sandbox con el agente real. Necesita el agente
con la sesión iniciada y un sandbox, gasta su cuota y falla si faltan. Ningún
workflow lo corre.
