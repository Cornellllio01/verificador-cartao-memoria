# Verificador de Cartão de Memória / Pendrive

Aplicação desktop em Python (Tkinter) para Windows que detecta cartões de memória falsificados ou com setores defeituosos gravando e verificando dados pseudoaleatórios diretamente na unidade selecionada.

## Como funciona

1. **Seleção da unidade:** lista unidades removíveis e discos secundários no Windows (a unidade do sistema é ignorada por segurança).
2. **Etapa 1/2 — Gravação:** grava blocos de 1 MiB com bytes pseudoaleatórios gerados a partir de uma semente fixa (`SEED`) diretamente no dispositivo (`FILE_FLAG_NO_BUFFERING | FILE_FLAG_WRITE_THROUGH`).
3. **Etapa 2/2 — Verificação:** lê o arquivo diretamente do dispositivo sem usar o cache da RAM do Windows (`FILE_FLAG_NO_BUFFERING`) e compara byte por byte com a sequência esperada.
4. **Limpeza automática:** ao finalizar ou cancelar, remove automaticamente o arquivo temporário criado pelo teste.

## Requisitos

- Windows
- Python 3.10 ou superior (usa apenas biblioteca padrão: `tkinter`, `ctypes`, `threading`, `queue`, `random`, `shutil`)

## Como executar

```powershell
python verificador_cartao.py
```

## Observações importantes

- O programa testa apenas o **espaço livre** disponível na unidade (ou o tamanho personalizado em MB informado). Para validar um cartão inteiro, formate-o ou remova arquivos existentes antes de iniciar.
- Este projeto não altera nem apaga arquivos já existentes na unidade.
