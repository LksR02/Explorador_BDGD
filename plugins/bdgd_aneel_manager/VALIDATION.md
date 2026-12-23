# Validação do Explorador BDGD

## Versão 0.23.0

242 testes automatizados passam no Python do QGIS 4.4.0 (Qt 6), no Windows. Eles
usam bases sintéticas no modelo publicado pela ANEEL, serviços de IA simulados e
nenhuma credencial real. Cobrem:

- preparação e consulta das bases, bloqueio de escrita, de outros arquivos e de
  tabelas alheias, e interrupção de consultas longas;
- conversa completa no painel novo e no simples, gráficos, histórico, erros,
  cancelamento e troca do nível de esforço no meio de uma resposta;
- mapas: origem das camadas, estilos, ordem, legenda, roteiro, projeto salvo e
  reaberto, PDF, e fundo de mapa fora do ar;
- login, renovação e armazenamento de credenciais;
- servidor MCP, lista oficial de publicações, download e descarga do plugin.

**Mapa com dados reais.** No QGIS 4.4.0 Desktop, o pedido de um mapa didático de
Goiás foi montado com as bases Equatorial GO 2025 e CHESP 2025, lidas de um
PostgreSQL com 14 bases: rede de média tensão completa (2,16 milhões de trechos),
alta tensão, subestações, geração, consumidores livres com CNAE e quatro cenas, em
cerca de 20 segundos. O PDF de quatro páginas ficou com menos de 4 MB. As chamadas foram as de uma IA
simulada: a qualidade do mapa escolhido por uma IA real não foi medida.

**Fluidez.** Tempo em que a interface do QGIS ficou presa, na mesma máquina:

| Situação | Antes | 0.23.0 |
|---|---:|---:|
| Enquanto uma resposta chega | 32% do tempo | 1 a 4% |
| Abrir uma conversa longa | 1,6 a 2,2 s | 0,3 s, sem travar |
| Abrir a janela do Explorador | 1,8 a 2,6 s | 0,4 s |
| Trocar de distribuidora | 0,9 a 1,2 s | 0,1 s |
| Perfil "Base completa" no PostgreSQL | 1,4 s | menos de 0,1 s |

**Encerramento e memória.** O QGIS fechou normalmente, em cerca de 1 segundo, com o
mapa montado, com uma resposta em andamento e com o catálogo aberto. A integridade
da memória do processo foi conferida durante o mapa de Goiás, sem falhas. Em 55
fechamentos de teste, um não terminou; ele não se repetiu e a causa não foi
encontrada.

**Importação.** scripts/test_postgres_import_integration.py repete 31 verificações em
um PostgreSQL isolado com base sintética: cópia única, contagens, proteção contra
mudanças, consultas e mapas, e remoção das cópias dev da versão 0.22.0.

**Qt 5.** O painel novo e as telas foram exercitados com PyQt 5.15 e o motor de
páginas dessa versão, fora do QGIS; o desenho de camadas não pôde ser testado assim.

Ainda não verificados:

- respostas de contas reais de ChatGPT, Claude, Gemini, OpenAI e OpenRouter com as
  ferramentas de mapa novas;
- QGIS 3 completo;
- macOS e Linux.

## Versão 0.22.0

As consultas do assistente em PostgreSQL foram conferidas em um servidor 16.2
descartável: 115 verificações com superusuário e usuário comum, entre elas 74
tentativas de ler outras tabelas, ler arquivos do servidor ou escrever, todas
recusadas. O servidor MCP foi verificado com o cliente oficial em Python, por HTTP
e por entrada e saída padrão.

A base real CHESP 2025 (43 tabelas, 264.704 registros) foi importada para um
PostgreSQL isolado em 33 segundos, com contagens iguais às do arquivo.

Todas as bases ficam disponíveis ao mesmo tempo: sete anos da CHESP foram
consultados juntos no QGIS 4.4.0, dois no PostgreSQL e cinco em arquivo, e treze
bases sintéticas em arquivo superaram o limite de dez do SQLite, que passou a
valer só para uma mesma consulta.

O plugin compara o ano publicado com o período declarado na tabela BASE. O
arquivo que a ANEEL lista como CHESP 2023 traz o período de 2024 e repete as
43.303 linhas de baixa tensão de 2024, e a CHESP 2021 declara o período de
fevereiro de 2020 a janeiro de 2021; a IA e o painel avisam sobre isso.

## Mudança do banco de unidade

Um banco real de teste foi movido entre duas unidades NTFS e de volta, pelo código
e pela janela do QGIS 4.4.0, com camadas e IA conectadas. Cancelamento, conteúdo
divergente, destino ocupado, unidade de rede e unidade ausente deixam o banco
onde estava e não criam um banco vazio.

## Banco local

O teste de integração do banco passou na versão 0.22.0, no QGIS 4.4.0, com 10
verificações: criação do banco com pacotes oficiais, ativação do PostGIS,
preservação de registros sintéticos, reabertura, reinício, conflito de porta,
leitura pelo QGIS/GDAL e abertura automática pela interface.

Na 0.21.0 o primeiro uso falha com "Não foi possível baixar os componentes do
banco": o OSGeo moveu o PostGIS 3.6.2 para a pasta archive/ ao publicar a versão
3.7.0. A 0.22.0 procura o pacote nos dois lugares, com o mesmo checksum.

## Como reproduzir

Utilize scripts/test_plugin.py e scripts/test_managed_database_integration.py com
o Python do QGIS. O teste de integração exige os ZIPs oficiais previamente
baixados em logs/bootstrap_downloads/; veja as URLs e checksums em
managed_database.py. Bancos, credenciais e relatórios de análises locais não
acompanham esta distribuição.

A validação é descritiva e funcional. O plugin não fornece um método de previsão
de demanda validado e não substitui a avaliação de qualidade dos dados, cobertura
histórica, chaves cadastrais ou hipóteses de amostragem. Respostas geradas por IA
podem conter erros e devem ser conferidas pelo SQL e pelos dados exibidos.
