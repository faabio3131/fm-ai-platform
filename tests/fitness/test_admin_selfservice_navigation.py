"""Protege os caminhos de configuração autônoma do restaurante no Kordena Web."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODULE_REGISTRY = ROOT / "web/src/features/shell/module-registry.ts"
BACKOFFICE_HOME = ROOT / "web/src/features/backoffice/components/BackofficeHome.tsx"
FICHA = ROOT / "web/src/features/backoffice/catalogo/components/FichaTecnicaWorkspace.tsx"


def test_modulos_protegidos_de_cadastro_visiveis_no_proprietario() -> None:
    source = MODULE_REGISTRY.read_text(encoding="utf-8")
    for module_id, path, permission in (
        ("admin-catalogo", "/admin/catalogo", "catalogo.visualizar"),
        ("admin-estoque", "/admin/estoque", "estoque.visualizar"),
    ):
        marker = f'id: "{module_id}"'
        assert marker in source
        block = source[source.index(marker) : source.index("},", source.index(marker))]
        assert f'href: "{path}"' in block
        assert 'group: "proprietario"' in block
        assert '"admin.acessar"' in block
        assert '"configuracao.alterar"' in block
        assert f'"{permission}"' in block
        assert (ROOT / "web/src/app" / path.lstrip("/") / "page.tsx").is_file()


def test_primeiros_passos_utiliza_modulos_autorizados_sem_bypass() -> None:
    source = BACKOFFICE_HOME.read_text(encoding="utf-8")
    assert "availableShellModules(auth.permissions)" in source
    assert '"admin-catalogo"' in source
    assert '"admin-estoque"' in source
    assert "modules.find((module) => module.id === id)" in source
    assert 'aria-labelledby="configurar-estabelecimento"' in source


def test_importacao_cardapio_por_arquivo_e_texto_ja_construida() -> None:
    source = FICHA.read_text(encoding="utf-8")
    assert "importarCardapioGeminiPorArquivo" in source
    assert "importarCardapioGeminiPorTexto" in source
    assert 'accept="image/png,image/jpeg,application/pdf"' in source


if __name__ == "__main__":
    test_modulos_protegidos_de_cadastro_visiveis_no_proprietario()
    test_primeiros_passos_utiliza_modulos_autorizados_sem_bypass()
    test_importacao_cardapio_por_arquivo_e_texto_ja_construida()
