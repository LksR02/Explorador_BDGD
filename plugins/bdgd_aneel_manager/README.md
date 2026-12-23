# Explorador BDGD 0.22.0

Plugin QGIS para facilitar o acesso, a compreensão e o uso das bases BDGD da ANEEL.
Copyright © 2026 Lucas Aragão. Licença: GNU GPL v3.0 (GPL-3.0-only); veja LICENSE.

## Instalação e primeiro uso

Instale o ZIP pelo gerenciador de complementos do QGIS. A barra de ferramentas
ganha dois botões: Explorador BDGD (bases, camadas e análises) e Assistente
BDGD (perguntas em linguagem natural). Versão experimental, validada com QGIS
4.4.0; os metadados declaram QGIS 3.28 a 4.99. Veja VALIDATION.md.

O plugin abre no Catálogo BDGD, que lê a lista oficial de publicações e baixa as geodatabases
escolhidas. Um catálogo CSV próprio, com os campos id, type, title, tags e
modified, continua aceito nas opções avançadas.

Depois do download, cada base pode ser usada localmente ou importada para o
PostgreSQL/PostGIS em duas versões: a original, protegida, e a dev, editável. Em
Windows de 64 bits, o plugin instala o banco na primeira importação: cerca de
480 MiB de download e 3 GiB livres.

## Assistente BDGD

- Escolha as bases, conecte uma IA (ChatGPT, Claude, Gemini, OpenAI, OpenRouter
  ou um modelo local) e pergunte. Cada resposta traz fontes, SQL e dados.
- Consulta todas as BDGDs baixadas ou importadas, e só elas. Consultas só leem; alterações só
  acontecem na versão dev e com a aprovação do usuário no QGIS.
- O servidor MCP local, desativado por padrão, atende Claude Code, Claude
  Desktop, Codex, VS Code e outros programas do mesmo computador.
- A IA escolhida recebe a pergunta, a descrição das tabelas consultadas, com
  exemplos de valores, e até 100 linhas de cada resultado.

O código fica em assistant/. dicionario_bdgd.json resume o Manual de Instruções
da BDGD, revisão 5, da ANEEL.

## Recursos

- Nomes acessíveis e descrições para entidades e campos, preservando códigos oficiais.
- Organização e carregamento de camadas por distribuidora, ano e tema.
- Lista oficial de publicações da ANEEL, com download e exploração dos arquivos.
- Perguntas em linguagem natural, com gráficos e camadas no mapa.
- Análises descritivas, amostragem, indicadores, gráficos e exportações.
- Preservação das bases do banco local administrado pelo plugin.

Documentação e contribuições: https://github.com/LksR02/Explorador_BDGD
Os dados da ANEEL e os componentes de terceiros mantêm suas próprias licenças.
