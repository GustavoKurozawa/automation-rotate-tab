import time
from web_automation_engine import WebAutomationEngine

def fetch_title(driver, url):
    print(f"[{url}] Acessando página...")
    driver.get(url)
    
    # Aguarda a página carregar (simplificado)
    time.sleep(2)
    
    title = driver.title
    print(f"[{url}] Título encontrado: '{title}'")
    return title

def main():
    print("Iniciando a Web Automation Engine com 2 sessões...")
    engine = WebAutomationEngine(pool_size=2)
    
    print("Registrando a tarefa de extração de título...")
    engine.register_task("get_title", fetch_title)
    
    # Executa a tarefa para duas URLs paralelamente (ocupando as duas sessões)
    urls = [
        "https://www.example.com",
        "https://httpbin.org/html"
    ]
    
    print("Enviando requisições em paralelo...")
    task1 = engine.run("get_title", url=urls[0])
    task2 = engine.run("get_title", url=urls[1])
    
    # Aguardando a conclusão das tarefas (bloqueia até retornar)
    task1.result()
    task2.result()
    
    print("Recuperando métricas das sessões:")
    status = engine.status()
    print(f"- Total de sessões: {status['total_sessions']}")
    print(f"- Sessões ociosas: {status['idle']}")
    
    print("Encerrando a engine e fechando os navegadores...")
    engine.shutdown()
    print("Processo finalizado com sucesso!")

if __name__ == "__main__":
    main()
