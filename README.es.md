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

Convierte un ticket en un pull request revisado, con cuatro agentes.

![Flujo desde el ticket hasta el pull request revisado](docs/flow.svg)

1. El analyst lee el ticket y el repo, y escribe una spec: criterios de
   aceptación, modo y los comandos del ticket que verifican el trabajo.
2. El usuario responde en el chat las preguntas abiertas de la spec, pide
   cambios o la abandona. Una spec sin preguntas se aprueba sola.
3. El tester busca los tests del repo y los corre en la rama nueva
   `feature/<ticket>`. Cuando ya fallan, la corrida se pausa y pregunta.
4. El worker implementa el cambio en esa rama. Cuando lo frena algo que solo el
   usuario puede resolver, la corrida se pausa y pregunta.
5. Los checks corren los comandos de la spec, los tests del repo, que el tester
   vuelve a correr, y el hook de commit. Una falla vuelve al worker sin llamar
   al reviewer.
6. El reviewer compara el diff con cada criterio, y rechaza los tests
   debilitados. También elige el esfuerzo de la review de PR Agent.
7. El cambio se commitea, se pushea y se abre como pull request. La factory
   espera su review, atiende cada hallazgo y espera la review de cada
   corrección, hasta que no queda nada por corregir.
8. Ready for Approval: el usuario revisa el pull request y lo mergea.

El trabajo abandonado va a un stash de Git.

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
  seguir con una nota del usuario, los tests que ya fallan, que se pueden
  arreglar, y un paso fallido, que se puede reintentar. Todas se pueden
  abandonar. Cada pregunta muestra qué pasó, qué cambia y qué hace cada opción.
- El link "PR" abre el pull request en `linear.review`.
- Cae confeti cuando el pull request está listo para revisar.

El servidor acepta respuestas solo de su propia página y de la línea de
comandos.

## Logs

Una corrida que termina como `delivered`, `unresolved` o `abandoned` deja su log
en `data/<ticket>-factory-log.json`: el estado que muestra la página, con un
número de versión. Una corrida que se cortó sin log lo recibe cuando el ticket
vuelve a empezar. Un log que sigue ahí de una corrida anterior se renombra a
`<ticket>-<number>-factory-log.json`.

`/factory` adjunta el log al ticket cuando termina la corrida, como un adjunto
nuevo, y borra la copia local una vez adjuntada. Un log que queda en `data/`
está pendiente, y el próximo `/factory <ticket>` lo sube.

## Tests

El tester es el agente que corre los tests del repo, con el modelo más barato.
No edita archivos, y su único comando es un script de la factory que anota cada
comando, su exit code y su salida. El script corre un programa sin shell, con el
tiempo límite de `command_timeout_minutes`. Acepta herramientas conocidas de
test y de dependencias y los scripts del repo, y rechaza cualquier otro
programa, los caracteres de shell y el código escrito en el comando. Las
herramientas están en `programs.py`. El código decide con esa anotación si los
tests pasaron.

- En modo `project` busca tests en todo el repo, y en modo `prototype` en la
  carpeta del prototipo.
- Corre antes de que empiece el worker y en cada iteración antes del reviewer.
- Cuando informa un comando de test que no está en la anotación, se lo llama una
  vez más. Si el comando sigue faltando, el paso falla, y se puede reintentar o
  abandonar. Esto no gasta iteraciones.
- Un comando de la spec que también es un test del repo, en la misma carpeta,
  corre una vez en cada check.
- Un repo sin tests recibe los comandos de la spec y el hook de commit.

Los tests que ya fallan antes del worker pausan la corrida, con su log:

- `fix`: el worker los repara en el mismo pull request.
- `abandon`: la corrida termina como `abandoned`.

El worker corrige la causa de una falla. Cambia un test solo cuando la spec
cambia ese comportamiento o el test está mal, y el reviewer rechaza un test
debilitado.

## Límite de iteraciones

Una iteración es una pasada del flujo: worker, checks, reviewer y, con un pull
request abierto, su review. Una corrida tiene 5 como máximo, de principio a fin.
Los checks fallidos, un rechazo del reviewer y los hallazgos de la review a
corregir o verificar empiezan la siguiente. Un worker bloqueado que sigue y un
paso reintentado quedan en la misma iteración.

Sin iteraciones disponibles, la corrida termina como `unresolved`, con el
motivo. No pregunta nada, y el repo vuelve a la rama base.

- Sin un pull request, el trabajo se commitea, se pushea y se abre como un draft
  que dice qué falta. El trabajo que rechaza el hook de commit, o que tiene
  archivos que pueden contener secretos, va a un stash de Git. También va una
  corrida sin cambios.
- Con un pull request, la corrección sin terminar va a un stash de Git, y el
  pull request queda como estaba.
- Con hallazgos de la review a corregir o verificar, cada uno se responde en el
  pull request como no corregido o no verificado.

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
el código y las reglas del usuario y del repo:

| Hallazgo                               | Qué pasa                       |
| -------------------------------------- | ------------------------------ |
| Correcto                               | El worker lo corrige           |
| Correcto, pero cambia la spec          | Vuelve al analyst              |
| Correcto, pero pide una decisión nueva | Va a un ticket nuevo           |
| Correcto, pero es anterior al PR       | Va a un ticket nuevo           |
| Estilo que ninguna regla pide          | Se descarta                    |
| Falso                                  | Se descarta                    |
| No se puede saber leyendo              | El worker intenta reproducirlo |

Una decisión nueva es una de arquitectura. Para reproducir un hallazgo, el
worker escribe un test, y lo corrige si el test falla.

- Un hallazgo que cambia la spec empieza una iteración en el analyst, que
  actualiza la spec para el mismo pull request. La corrida se pausa por el
  usuario solo cuando la spec nueva tiene preguntas abiertas o comandos nuevos.
- Un test que reproduce un hallazgo queda junto a su corrección. Uno que pasa se
  borra. Cuando no se reproduce ningún hallazgo y no queda nada más por
  corregir, la corrida termina sin un commit nuevo.
- Una corrección pasa por los checks y el reviewer, y se pushea al mismo pull
  request. La corrida espera la review del commit nuevo y la atiende como la
  primera.
- La corrida termina como `delivered` cuando la última review no deja nada por
  corregir ni verificar.
- Un hallazgo para un ticket es un hecho `new_ticket`, y la corrida sigue.
  `/factory` crea el ticket, relacionado con el de la corrida.
- Desde la segunda review, un hallazgo que repite uno que quedó sin corregir
  recibe la misma respuesta.
- Abandonar deja abierto el pull request y guarda en un stash la corrección sin
  terminar.

Cada hallazgo se responde en su propio thread. Uno sin thread, de la review
principal, se responde en un comentario nuevo que lo cita.

| Hallazgo            | Respuesta                              | Thread   |
| ------------------- | -------------------------------------- | -------- |
| Corregido           | El commit que lo corrige               | Resuelto |
| Descartado          | Por qué                                | Abierto  |
| Para un ticket      | Por qué no se corrige acá              | Abierto  |
| No reproducido      | Qué se probó                           | Abierto  |
| Sin más iteraciones | Que queda sin corregir o sin verificar | Abierto  |

## Modos

| Modo        | Dónde                                      | Checks                                  |
| ----------- | ------------------------------------------ | --------------------------------------- |
| `project`   | El repo del ticket                         | Tests del repo, comandos del ticket     |
| `prototype` | Una carpeta nueva en el repo de prototipos | Tests de la carpeta, uno o dos comandos |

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
uv run factory resume DEV-12 fix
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
- Los agentes editan solo dentro del repo. El worker puede correr los comandos
  de la spec y los comandos de test que el tester corrió antes de que empezara.
  Puede borrar archivos y carpetas trackeados con `git rm`, y los agentes no
  tienen ningún otro comando de Git que cambie algo.
- Los comandos de la spec y los tests corren el código que escribió el worker,
  con los permisos del usuario. El tester elige los comandos que le pasa al
  script, y corren sin preguntarle al usuario. El script limita los programas,
  pero un script del repo puede hacer todo lo que puede el usuario.

## Desarrollo

```bash
./run-tests.sh
```
