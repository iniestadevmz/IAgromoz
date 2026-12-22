from dataclasses import dataclass


@dataclass
class AIResult:
    """Resposta de um fornecedor de IA, com os tokens gastos (para o custo)."""
    text: str
    ok: bool
    provider: str = ''
    model: str = ''
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    @classmethod
    def failed(cls, provider, model, **tokens):
        return cls(text='', ok=False, provider=provider, model=model, **tokens)

    def usage_fields(self):
        """Campos para gravar na ChatMessage da resposta."""
        return {
            'provider': self.provider,
            'model': self.model,
            'input_tokens': self.input_tokens,
            'output_tokens': self.output_tokens,
            'cache_read_tokens': self.cache_read_tokens,
            'cache_write_tokens': self.cache_write_tokens,
        }
