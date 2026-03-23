# Web Automation Engine

Um gerenciador de sessões de navegadores simultâneos de alta performance construído com Python e Selenium. A **WebAutomationEngine** foca em confiabilidade, robustez e velocidade, abstraindo problemas comuns de automação web, como ciclo de vida de sessões, rotação de proxies, gerenciamento de identidade e agendamento de tarefas.

## 🚀 Funcionalidades Principais

* **Pool de Sessões (Session Pool)**: Evita inicialização lenta de navegadores mantendo um pool de navegadores já prontos e abertos ("pre-warming").
* **Isolamento de Perfis (Profile Isolation)**: Cada sessão tem seu próprio `user-data-dir` isolado para que cookies, storages e caches não vazem entre abas/instâncias.
* **Assincronismo e Execução Paralela**: Abstrai a execução multi-thread para que scripts locais injetem comandos de raspagem assíncronos diretamente nos navegadores abertos. 
* **Agendamento de Tarefas (Scheduling)**: Possui scheduler embutido para agendamento de repetição (`schedule`) ou execuções em momentos exatos no futuro (`schedule_at`).
* **Rotação de Identidades (Identity & Proxy Rotation)**: Rotaciona automaticamente:
    * **Proxy URLs** (via Round-Robin em pool).
    * **Resolução de Tela** (Viewports aleatórias).
    * **User-Agents** (Alterna automaticamente entre perfis mobile, MacOS, Windows e Linux).
* **Tolerância a Falhas**: Tratamento ativo para instabilidade de provedores de proxies e erros de carregamento, refazendo as ligações.
* **Desligamento Seguro (Graceful Shutdown)**: Trata da eliminação de processos zumbi, arquivos de perfil e memórias antes de fechar a thread principal.

## 📦 Como Instalar

```bash
# 1. Crie e ative seu ambiente virtual (recomendado)
python -m venv venv
# no Windows (PowerShell): .\venv\Scripts\activate
# no Linux/Mac: source venv/bin/activate

# 2. Instale as dependências (Selenium e Pytest para testar)
pip install selenium pytest

# 3. Certifique-se de que tenha o Google Chrome instalado na máquina.
```

## 💻 Exemplo de Uso (Como Funciona)

A Engine injeta um objeto `WebDriver` do Selenium como primeiro argumento da sua função.

```python
import time
from web_automation_engine import WebAutomationEngine

# 1. Defina a sua tarefa de navegação
def extrair_titulo(driver, url):
    driver.get(url)
    time.sleep(2)
    return driver.title

# 2. Inicialize a Engine com o número desejado de Sessões (ex: 2 navegadores Chrome Headless)
engine = WebAutomationEngine(pool_size=2)

# 3. Registre a sua tarefa dando um apelido a ela
engine.register_task("pegar_titulo", extrair_titulo)

# 4. Envie as execuções para rodar em paralelo no pool de navegadores
#    Pode ser enviado com kwargs que serão repassados à sua função.
task1 = engine.run("pegar_titulo", url="https://example.com")
task2 = engine.run("pegar_titulo", url="https://httpbin.org/html")

# 5. Aguarde o término e capture o retorno do driver
print(task1.result())
print(task2.result())

# 6. Desligue os browsers silenciosamente (Graceful Shutdown)
engine.shutdown()
```

## 🧪 Testes Unitários

Este projeto conta com uma cobertura extrema descrita pela suíte de 191 testes unitários incluídos no diretório `/tests`.
Para rodá-los:

```bash
python -m pytest tests/
```
