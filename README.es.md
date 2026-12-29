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
5. El reviewer compara el diff con cada criterio, y rechaza los tests
   debilitados. También elige el esfuerzo de la review de PR Agent.
6. El cambio se commitea, se pushea y se abre como pull request. La factory
   espera su review y corrige los hallazgos.
7. Ready for Approval: el usuario revisa el pull request y lo mergea.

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

## Límite de iteraciones

Una iteración es una pasada del flujo: worker, checks, reviewer y, con un pull
request abierto, su review. Una corrida tiene 5 como máximo, de principio a fin.
Los checks fallidos, un rechazo del reviewer y los hallazgos de la review a
corregir empiezan la siguiente. Un worker bloqueado que sigue y un paso
reintentado quedan en la misma iteración.

Sin iteraciones disponibles, la corrida termina como `unresolved`, con el
motivo. No pregunta nada, y el repo vuelve a la rama base.

- Sin un pull request, el trabajo se commitea, se pushea y se abre como un draft
  que dice qué falta. El trabajo que rechaza el hook de commit, o que tiene
  archivos que pueden contener secretos, va a un stash de Git. También va una
  corrida sin cambios.
- Con un pull request, la corrección sin terminar va a un stash de Git, y el
  pull request queda como estaba.
- Con hallazgos de la review a corregir, cada uno se anota en el pull request
  como no corregido.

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

El reviewer puntúa cada hallazgo de la review del 1 al 10:

| Hallazgo                | Qué pasa                    |
| ----------------------- | --------------------------- |
| 5 o más                 | El worker lo corrige        |
| Menos de 5              | Se anota en el pull request |
| 5 o más, cambia la spec | Vuelve al analyst           |

- La nota en el pull request dice por qué no se corrigió el hallazgo. Un
  hallazgo sobre una línea se responde en su propio thread, y cualquier otro en
  un comentario nuevo.
- Un hallazgo que cambia la spec empieza una iteración en el analyst, que
  actualiza la spec para el mismo pull request. La corrida se pausa por el
  usuario solo cuando la spec nueva tiene preguntas abiertas o comandos nuevos.
- Una corrección pasa por los checks y el reviewer, y se pushea al mismo pull
  request. Sus iteraciones cuentan para el límite de la corrida.
- La corrida termina después de la corrección, sin esperar otra review.
- Abandonar deja abierto el pull request y guarda en un stash la corrección sin
  terminar.

## Modos

| Modo        | Dónde                                      | Checks                    |
| ----------- | ------------------------------------------ | ------------------------- |
| `project`   | El repo del ticket                         | Sus tests, linter y build |
| `prototype` | Una carpeta nueva en el repo de prototipos | Uno o dos comandos        |

## Instalación

Necesita [uv](https://docs.astral.sh/uv/), la
[CLI de GitHub](https://cli.github.com/) y la CLI del agente de código, las dos
con la sesión iniciada.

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
spec escrita, spec aprobada, freno, decisión, pull request y el motivo de cada
iteración rechazada. La última línea es el resultado. El progreso va a `stderr`.

`list_price_usd` es lo que costarían las llamadas a los agentes al precio de
lista de la API.

## Límites

- El repo no puede tener cambios sin commitear, y queda en la rama de la factory
  hasta que termina la corrida. Trabaja una corrida a la vez, y una que espera
  la aprobación de su spec cuenta como trabajando.
- La rama sale de la copia remota de la rama en la que está el checkout, que
  tiene que ser `develop` en un repo que la tenga. El pull request va a ella.
- Los agentes editan solo dentro del repo. El worker puede borrar sus archivos y
  carpetas trackeados con `git rm`, y los agentes no tienen ningún otro comando
  de Git que cambie algo. Los comandos de la spec corren el código que escribió
  el worker, con los permisos del usuario.

## Desarrollo

```bash
./run-tests.sh
```
