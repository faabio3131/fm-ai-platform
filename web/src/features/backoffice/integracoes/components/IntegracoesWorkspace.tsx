'use client';

import { useState, useCallback, useEffect } from 'react';
import { Card, CardContent, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Badge } from '@/components/ui/badge';
import { ApiError } from '@/lib/api';
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog';
import {
  listarIntegracoes,
  salvarIntegracao,
  executarHealthcheck,
  homologarIntegracao,
  gerarQrEvolution,
  verificarEstadoEvolution,
  desconectarEvolution,
  EvolutionConexaoResponse,
  Integracao,
  ConfiguracaoSalva,
  IntegracoesPutRequest,
  HealthcheckResponse,
} from '../services/integracoes-api';
import {
  PARAMETRO_LABELS,
  CREDENCIAL_LABELS,
  AMBIENTE_LABELS,
  PRONTIDAO_LABELS,
  PRONTIDAO_COLORS,
} from '../constants';

function mensagemErroIntegracao(error: unknown, fallback: string): string {
  if (error instanceof ApiError) {
    if (error.code === 'seguranca.admin_step_up_exigido') {
      return 'Sessão administrativa expirada. Confirme novamente sua identidade na área Proprietário e tente de novo. Os campos preenchidos foram preservados.';
    }
    if (error.code === 'seguranca.admin_acesso_exigido') {
      return 'Sua sessão não possui acesso administrativo para alterar integrações.';
    }
    if (error.code === 'seguranca.integracao_gerenciar_exigido') {
      return 'Sua sessão não possui permissão para gerenciar integrações.';
    }
    if (error.code) return error.code;
  }
  return error instanceof Error ? error.message : fallback;
}

interface IntegracaoDetailDialogProps {
  integracao: Integracao;
  onSave: (config: ConfiguracaoSalva) => void;
  onHealthcheck: (configId: string) => Promise<HealthcheckResponse>;
  onHomologar: (configId: string, evidenciaRef: string) => Promise<void>;
}

function IntegracaoDetailDialog({
  integracao,
  onSave,
  onHealthcheck,
  onHomologar,
}: IntegracaoDetailDialogProps) {
  const [activeTab, setActiveTab] = useState<'config' | 'healthcheck' | 'homologacao'>('config');
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [homologating, setHomologating] = useState(false);
  const [healthcheckResult, setHealthcheckResult] = useState<{
    sucesso: boolean;
    mensagem: string;
    detalhes?: Record<string, unknown>;
    evidenciaRef?: string;
  } | null>(null);
  const [homologacaoEvidencia, setHomologacaoEvidencia] = useState('');
  const [homologacaoError, setHomologacaoError] = useState('');
  const [formData, setFormData] = useState<{
    conta_externa: string;
    ambiente: string;
    habilitada: boolean;
    parametros: Record<string, string | number | boolean | null>;
    credenciais: Record<string, string>;
  }>({
    conta_externa: integracao.configuracao?.conta_externa || 'principal',
    ambiente: integracao.configuracao?.ambiente || 'sandbox',
    habilitada: integracao.configuracao?.habilitada || false,
    parametros: integracao.configuracao?.parametros || {},
    credenciais: {},
  });
  const [versao, setVersao] = useState(integracao.configuracao?.versao || 0);
  const [evolutionBusy, setEvolutionBusy] = useState(false);
  const [evolutionConexao, setEvolutionConexao] = useState<EvolutionConexaoResponse | null>(null);
  const [evolutionError, setEvolutionError] = useState('');

  const configId = integracao.catalogo.servico + '--' + integracao.catalogo.provedor;
  const ehEvolution =
    integracao.catalogo.servico === 'mensageria.whatsapp' &&
    integracao.catalogo.provedor === 'evolution';

  const handleEvolution = async (
    acao: (id: string) => Promise<EvolutionConexaoResponse>,
  ) => {
    setEvolutionBusy(true);
    setEvolutionError('');
    try {
      setEvolutionConexao(await acao(configId));
    } catch (err: unknown) {
      setEvolutionError(
        mensagemErroIntegracao(
          err,
          'Não foi possível falar com a Evolution. Revise a configuração salva ou tente novamente.',
        ),
      );
    } finally {
      setEvolutionBusy(false);
    }
  };

  const handleParametroChange = (nome: string, valor: string) => {
    setFormData((prev) => ({
      ...prev,
      parametros: { ...prev.parametros, [nome]: valor || null },
    }));
  };

  const handleCredencialChange = (papel: string, valor: string) => {
    setFormData((prev) => ({
      ...prev,
      credenciais: { ...prev.credenciais, [papel]: valor },
    }));
  };

  const handleSave = async () => {
    setSaving(true);
    setHealthcheckResult(null);
    try {
      const payload: IntegracoesPutRequest = {
        servico: integracao.catalogo.servico,
        provedor: integracao.catalogo.provedor,
        conta_externa: formData.conta_externa,
        ambiente: formData.ambiente as 'sandbox' | 'homologacao' | 'producao',
        parametros: Object.entries(formData.parametros).map(([nome, valor]) => ({
          nome,
          valor,
        })),
        credenciais: Object.entries(formData.credenciais)
          .filter(([, valor]) => valor.trim() !== '')
          .map(([papel, valor]) => ({ papel, valor })),
        habilitada: formData.habilitada,
        versao,
      };

      const resultado = await salvarIntegracao(integracao.catalogo.servico + '--' + integracao.catalogo.provedor, payload);
      setVersao(resultado.versao);
      setFormData((prev) => ({ ...prev, credenciais: {} }));
      setHealthcheckResult({ sucesso: true, mensagem: 'Configuração salva com sucesso' });
      onSave(resultado);
    } catch (err: unknown) {
      const mensagem = mensagemErroIntegracao(err, 'Erro ao salvar configuração');
      setHealthcheckResult({ sucesso: false, mensagem });
    } finally {
      setSaving(false);
    }
  };

  const handleHealthcheck = async () => {
    setTesting(true);
    setHealthcheckResult(null);
    try {
      const resultado = await onHealthcheck(
        integracao.catalogo.servico + '--' + integracao.catalogo.provedor,
      );

      if (resultado.executado && !resultado.erro) {
        if (resultado.evidencia_ref) {
          setHomologacaoEvidencia(resultado.evidencia_ref);
          setHomologacaoError('');
        }
        setHealthcheckResult({
          sucesso: true,
          mensagem: 'Healthcheck executado com sucesso',
          detalhes: resultado.detalhes || undefined,
          evidenciaRef: resultado.evidencia_ref || undefined,
        });
      } else {
        setHealthcheckResult({
          sucesso: false,
          mensagem: resultado.erro || 'Healthcheck não foi executado',
          detalhes: resultado.detalhes || undefined,
          evidenciaRef: resultado.evidencia_ref || undefined,
        });
      }
    } catch (err: unknown) {
      const mensagem = mensagemErroIntegracao(err, 'Erro ao executar healthcheck');
      setHealthcheckResult({ sucesso: false, mensagem });
    } finally {
      setTesting(false);
    }
  };

  const handleHomologar = async () => {
    if (!homologacaoEvidencia.trim()) {
      setHomologacaoError('Informe a referência da evidência de homologação');
      return;
    }
    setHomologating(true);
    setHomologacaoError('');
    try {
      await onHomologar(integracao.catalogo.servico + '--' + integracao.catalogo.provedor, homologacaoEvidencia);
      setHomologacaoError('');
      setHealthcheckResult({ sucesso: true, mensagem: 'Homologação registrada com sucesso' });
    } catch (err: unknown) {
      const mensagem = mensagemErroIntegracao(err, 'Erro ao homologar');
      setHomologacaoError(mensagem);
    } finally {
      setHomologating(false);
    }
  };

  const config = integracao.configuracao;
  const spec = integracao.catalogo;
  const apenasCadastro = spec.runtime_operacional === false;
  const configuracaoSalva = Boolean(config);
  const configuracaoHabilitada = Boolean(config?.habilitada);
  const prontidaoHomologavel = Boolean(
    config && ["configurado", "pronto"].includes(config.prontidao.estado),
  );

  const blockerHealthcheck = !configuracaoSalva
    ? 'Salve a configuração antes de executar o teste real.'
    : !configuracaoHabilitada
      ? 'Habilite e salve a integração antes de executar o teste real.'
      : null;

  const blockerHomologacao = apenasCadastro
    ? 'Este provedor tem apenas cadastro de credenciais, sem adapter de transações certificado.'
    : !configuracaoSalva
    ? 'Salve a configuração antes de homologar esta integração.'
    : !configuracaoHabilitada
      ? 'Habilite e salve a integração antes de homologar.'
      : !prontidaoHomologavel
        ? 'A configuração ainda está incompleta. Corrija os parâmetros ou credenciais pendentes e salve novamente.'
        : null;

  return (
      <DialogContent className="max-w-3xl max-h-[86vh] overflow-y-auto p-0">
        <DialogHeader className="px-5 py-4 border-b">
          <DialogTitle className="text-lg flex items-center gap-2">
            {spec.label}
            <Badge variant="secondary" className="ml-2">
              {config ? PRONTIDAO_LABELS[config.prontidao.estado] : 'Não configurada'}
            </Badge>
          </DialogTitle>
        </DialogHeader>

        <div className="border-b px-5 py-2">
          <div className="flex gap-4" role="tablist">
            <button
              role="tab"
              aria-selected={activeTab === 'config'}
              onClick={() => setActiveTab('config')}
              className={`px-3 py-2 text-sm font-medium border-b-2 transition-colors ${
                activeTab === 'config'
                  ? 'border-blue-500 text-blue-600'
                  : 'border-transparent text-gray-500 hover:text-gray-700'
              }`}
            >
              Configuração
            </button>
            <button
              role="tab"
              aria-selected={activeTab === 'healthcheck'}
              onClick={() => setActiveTab('healthcheck')}
              className={`px-3 py-2 text-sm font-medium border-b-2 transition-colors ${
                activeTab === 'healthcheck'
                  ? 'border-blue-500 text-blue-600'
                  : 'border-transparent text-gray-500 hover:text-gray-700'
              }`}
            >
              Testar Conexão
            </button>
            <button
              role="tab"
              aria-selected={activeTab === 'homologacao'}
              onClick={() => setActiveTab('homologacao')}
              className={`px-3 py-2 text-sm font-medium border-b-2 transition-colors ${
                activeTab === 'homologacao'
                  ? 'border-blue-500 text-blue-600'
                  : 'border-transparent text-gray-500 hover:text-gray-700'
              }`}
            >
              {config?.homologada ? 'Homologado' : 'Homologar'}
            </button>
          </div>
        </div>

        <div className="p-5 space-y-5">
          {healthcheckResult && (
            <div className={`p-4 rounded-lg border ${healthcheckResult.sucesso ? 'bg-green-50 text-green-800 dark:bg-green-900/20 border-green-200' : 'bg-red-50 text-red-800 dark:bg-red-900/20 border-red-200'}`}>
              <p className="font-medium">{healthcheckResult.mensagem}</p>
              {healthcheckResult.detalhes && (
                <pre className="mt-2 text-xs overflow-auto max-h-40">{JSON.stringify(healthcheckResult.detalhes, null, 2)}</pre>
              )}
              {healthcheckResult.evidenciaRef && (
                <div className="mt-2">
                  <Label className="text-xs font-medium">Referência de evidência:</Label>
                  <div className="flex gap-2 mt-1">
                    <Input
                      value={healthcheckResult.evidenciaRef}
                      readOnly
                      className="flex-1 text-xs bg-muted"
                    />
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => {
                        navigator.clipboard.writeText(healthcheckResult.evidenciaRef!);
                        setHealthcheckResult((prev) => prev ? { ...prev, mensagem: prev.mensagem + ' (copiado)' } : null);
                      }}
                    >
                      Copiar
                    </Button>
                  </div>
                </div>
              )}
            </div>
          )}

          {activeTab === 'config' && (
            <div className="space-y-6">
              {apenasCadastro && (
                <p role="status" className="rounded-lg border border-amber-400/30 bg-amber-500/10 p-3 text-sm text-amber-200">
                  Cadastro seguro disponível. Este provedor ainda não realiza operações
                  financeiras pelo Kordena. Cadastrar credenciais não habilita cobranças
                  ou transferências automaticamente.
                </p>
              )}
              <div className="grid gap-4 md:grid-cols-2">
                <div>
                  <Label htmlFor="conta_externa">Conta / identificação externa</Label>
                  <Input
                    id="conta_externa"
                    value={formData.conta_externa}
                    onChange={(e) => setFormData((prev) => ({ ...prev, conta_externa: e.target.value }))}
                    placeholder="principal"
                  />
                </div>
                <div>
                  <Label htmlFor="ambiente">Ambiente</Label>
                  <select
                    id="ambiente"
                    value={formData.ambiente}
                    onChange={(e: React.ChangeEvent<HTMLSelectElement>) => setFormData((prev) => ({ ...prev, ambiente: e.target.value }))}
                    className="flex h-10 w-full rounded-md border border-input bg-background px-3 py-2 text-sm ring-offset-background file:border-0 file:bg-transparent file:text-sm file:font-medium placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    <option value="sandbox">Sandbox</option>
                    <option value="homologacao">Homologação</option>
                    <option value="producao">Produção</option>
                  </select>
                </div>
              </div>

              <div className="flex items-center gap-3">
                <label className="relative inline-flex items-center cursor-pointer">
                  <input
                    type="checkbox"
                    id="habilitada"
                    checked={formData.habilitada}
                    onChange={(e: React.ChangeEvent<HTMLInputElement>) => setFormData((prev) => ({ ...prev, habilitada: e.target.checked }))}
                    className="sr-only peer"
                  />
                  <div
                    aria-hidden="true"
                    className={`w-11 h-6 shrink-0 cursor-pointer rounded-full border-2 border-transparent transition-colors peer-focus-visible:outline-none peer-focus-visible:ring-2 peer-focus-visible:ring-ring peer-focus-visible:ring-offset-2 peer-focus-visible:ring-offset-background peer-disabled:cursor-not-allowed peer-disabled:opacity-50 ${
                      formData.habilitada ? 'bg-primary' : 'bg-input'
                    }`}
                  >
                    <span
                      className={`pointer-events-none block h-5 w-5 rounded-full bg-background shadow-lg ring-0 transition-transform ${
                        formData.habilitada ? 'translate-x-5' : 'translate-x-0'
                      }`}
                    />
                  </div>
                </label>
                <Label htmlFor="habilitada" className="cursor-pointer">
                  Integração habilitada
                </Label>
              </div>

              <hr className="border-border" />

              <div>
                <Label className="block text-sm font-medium mb-2">Parâmetros da integração</Label>
                <div className="grid gap-4 md:grid-cols-2">
                  {spec.parametros_obrigatorios.map((param) => (
                    <div key={param}>
                      <Label htmlFor={`param_${param}`}>{PARAMETRO_LABELS[param] || param}</Label>
                      <Input
                        id={`param_${param}`}
                        value={String(formData.parametros[param] ?? '')}
                        onChange={(e) => handleParametroChange(param, e.target.value)}
                        placeholder={PARAMETRO_LABELS[param] || param}
                      />
                    </div>
                  ))}
                </div>
              </div>

              <hr className="border-border" />

              <div>
                <Label className="block text-sm font-medium mb-2">Credenciais protegidas</Label>
                <p className="text-sm text-muted-foreground mb-3">
                  Deixe vazio para manter a credencial atual. O valor salvo nunca é reexibido.
                </p>
                <div className="grid gap-4 md:grid-cols-2">
                  {[...spec.credenciais_obrigatorias, ...(spec.credenciais_opcionais ?? [])].map((cred) => (
                    <div key={cred}>
                      <Label htmlFor={`cred_${cred}`}>{CREDENCIAL_LABELS[cred] || cred}</Label>
                      <Input
                        id={`cred_${cred}`}
                        type="password"
                        value={formData.credenciais[cred] || ''}
                        onChange={(e) => handleCredencialChange(cred, e.target.value)}
                        placeholder={config?.credenciais_estado?.[cred] ? 'Configurada (deixe vazio para manter)' : 'Não configurada'}
                        autoComplete="new-password"
                      />
                      {config?.credenciais_estado?.[cred] && (
                        <p className="text-xs text-green-600 dark:text-green-400 mt-1">✓ Configurada</p>
                      )}
                    </div>
                  ))}
                </div>
              </div>


              {ehEvolution && (
                <>
                  <hr className="border-border" />
                  <div className="space-y-3">
                    <Label className="block text-sm font-medium">
                      Conexão do WhatsApp por QR Code
                    </Label>
                    <p className="text-sm text-muted-foreground">
                      Gere o QR Code e leia com o celular do número dedicado desta
                      unidade. A sessão nunca é compartilhada com outro cliente.
                    </p>
                    {!configuracaoSalva || !configuracaoHabilitada ? (
                      <p role="status" className="rounded-lg border border-amber-400/30 bg-amber-500/10 p-3 text-sm text-amber-200">
                        Salve a configuração acima (base_url, webhook_url, API Key e
                        webhook_token) com a integração habilitada antes de gerar o QR Code.
                      </p>
                    ) : (
                      <>
                        <div className="flex flex-wrap gap-2">
                          <Button
                            type="button"
                            size="sm"
                            disabled={evolutionBusy}
                            onClick={() => handleEvolution(gerarQrEvolution)}
                          >
                            {evolutionBusy ? 'Aguarde...' : 'Gerar / renovar QR'}
                          </Button>
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            disabled={evolutionBusy}
                            onClick={() => handleEvolution(verificarEstadoEvolution)}
                          >
                            Verificar conexão
                          </Button>
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            disabled={evolutionBusy}
                            onClick={() => handleEvolution(desconectarEvolution)}
                          >
                            Desconectar
                          </Button>
                        </div>
                        {evolutionError && (
                          <p role="alert" className="text-sm text-red-600 dark:text-red-400">
                            {evolutionError}
                          </p>
                        )}
                        {evolutionConexao?.estado === 'conectado' && (
                          <p role="status" className="rounded-lg border border-emerald-400/20 bg-emerald-500/10 p-3 text-sm text-emerald-300">
                            WhatsApp conectado e verificado nesta unidade.
                          </p>
                        )}
                        {evolutionConexao?.estado === 'desconectado' && (
                          <p role="status" className="text-sm text-muted-foreground">
                            Sessão desconectada. Gere um novo QR Code para conectar.
                          </p>
                        )}
                        {evolutionConexao?.estado === 'pendente' && evolutionConexao.qr_code && (
                          <div className="space-y-2">
                            <p role="status" className="text-sm text-muted-foreground">
                              Conexão pendente. Leia o QR Code com o WhatsApp do número
                              dedicado e depois clique em Verificar conexão.
                            </p>
                            {/* eslint-disable-next-line @next/next/no-img-element */}
                            <img
                              src={evolutionConexao.qr_code}
                              alt="QR Code para conectar o WhatsApp desta unidade"
                              width={256}
                              height={256}
                              className="rounded-lg border bg-white p-2"
                            />
                          </div>
                        )}
                        {evolutionConexao?.estado === 'pendente' && !evolutionConexao.qr_code && (
                          <p role="status" className="text-sm text-muted-foreground">
                            Conexão pendente. Gere o QR Code para ler com o celular.
                          </p>
                        )}
                      </>
                    )}
                  </div>
                </>
              )}

              <div className="flex gap-3 pt-4 border-t">
                <Button onClick={handleSave} disabled={saving} className="flex-1">
                  {saving ? 'Salvando...' : 'Salvar / atualizar'}
                </Button>
                <DialogClose asChild>
                  <Button variant="outline" disabled={saving}>
                    Cancelar
                  </Button>
                </DialogClose>
              </div>
            </div>
          )}

          {activeTab === 'healthcheck' && (
            <div className="space-y-4">
              <p className="text-sm text-muted-foreground">
                Executa uma chamada real ao provedor usando as credenciais já salvas.
                Não altera o estado de homologação. Requer PIN administrativo.
              </p>
              {spec.healthcheck_supported ? (
                blockerHealthcheck ? (
                  <div className="space-y-3 rounded-xl border border-amber-400/20 bg-amber-500/10 p-4">
                    <p className="text-sm font-medium text-amber-200">{blockerHealthcheck}</p>
                    <Button variant="outline" size="sm" onClick={() => setActiveTab('config')}>
                      Ir para Configuração
                    </Button>
                  </div>
                ) : (
                  <Button onClick={handleHealthcheck} disabled={testing}>
                    {testing ? 'Testando...' : 'Executar healthcheck real'}
                  </Button>
                )
              ) : (
                <div className="p-4 rounded-lg border bg-secondary text-secondary-foreground">
                  <p className="text-sm">Este provedor não possui healthcheck canônico implementado no backend.
                    A homologação deverá ser feita por evidência externa manual.</p>
                </div>
              )}
            </div>
          )}

          {activeTab === 'homologacao' && (
            config?.homologada ? (
              <div className="space-y-4">
                <div className="rounded-xl border border-emerald-400/20 bg-emerald-500/10 p-4">
                  <p className="font-semibold text-emerald-300">
                    Integração homologada e pronta
                  </p>
                  <p className="mt-1 text-sm leading-6 text-slate-400">
                    Esta integração já passou pela homologação técnica e está disponível
                    para os consumidores autorizados do Kordena.
                  </p>
                </div>

                <div>
                  <Label htmlFor="evidencia_ref_homologada">
                    Evidência registrada
                  </Label>
                  <Input
                    id="evidencia_ref_homologada"
                    value={config.evidencia_homologacao_ref || ''}
                    readOnly
                    className="bg-muted"
                  />
                </div>

                <div className="flex justify-end pt-4 border-t">
                  <DialogClose asChild>
                    <Button>Fechar</Button>
                  </DialogClose>
                </div>
              </div>
            ) : blockerHomologacao ? (
              <div className="space-y-3 rounded-xl border border-amber-400/20 bg-amber-500/10 p-4">
                <p className="text-sm font-medium text-amber-200">{blockerHomologacao}</p>
                <Button variant="outline" size="sm" onClick={() => setActiveTab('config')}>
                  Ir para Configuração
                </Button>
              </div>
            ) : (
              <div className="space-y-4">
                <p className="text-sm text-muted-foreground">
                  Registre a homologação após validação real do provedor.
                  Informe uma referência verificável (ticket, log sanitizado, execução de healthcheck).
                  Não cole tokens, chaves, PINs ou segredos neste campo.
                  Requer papel Administrador e PIN administrativo.
                </p>
                <div>
                  <Label htmlFor="evidencia_ref">Referência da evidência de homologação</Label>
                  <Input
                    id="evidencia_ref"
                    value={homologacaoEvidencia}
                    onChange={(e) => {
                      setHomologacaoEvidencia(e.target.value);
                      setHomologacaoError('');
                    }}
                    placeholder="Ex.: healthcheck://meta/2026-08-17/resultado-123"
                    maxLength={512}
                  />
                  {homologacaoError && (
                    <p className="text-sm text-red-600 dark:text-red-400 mt-1">{homologacaoError}</p>
                  )}
                </div>
                <div className="flex gap-3 pt-4 border-t">
                  <Button
                    onClick={handleHomologar}
                    disabled={homologating || !homologacaoEvidencia.trim()}
                    className="flex-1"
                  >
                    {homologating ? 'Homologando...' : 'Homologar'}
                  </Button>
                  <DialogClose asChild>
                    <Button variant="outline" disabled={homologating}>
                      Cancelar
                    </Button>
                  </DialogClose>
                </div>
              </div>
            )
          )}
        </div>
      </DialogContent>
  );
}

export function IntegracoesWorkspace() {
  const [integracoes, setIntegracoes] = useState<Integracao[]>([]);
  const [loading, setLoading] = useState(true);
  const [grupoAtivo, setGrupoAtivo] = useState<'pagamentos' | 'bancos' | 'outros'>('pagamentos');
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    async function load() {
      setLoading(true);
      setError(null);
      try {
        const response = await listarIntegracoes();
        if (!cancelled) setIntegracoes(response.integracoes);
      } catch (err: unknown) {
        if (!cancelled) {
          const mensagem = err instanceof Error ? err.message : 'Erro ao carregar integrações';
          setError(mensagem);
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    load();
    return () => {
      cancelled = true;
    };
  }, []);

  const handleSave = useCallback((config: ConfiguracaoSalva) => {
    setIntegracoes((prev) =>
      prev.map((i) =>
        i.catalogo.servico === config.servico &&
        i.catalogo.provedor === config.provedor
          ? { ...i, configuracao: config }
          : i
      )
    );
  }, []);

  const handleHealthcheck = useCallback(async (configId: string) => {
    return executarHealthcheck(configId);
  }, []);

  const handleHomologar = useCallback(async (configId: string, evidenciaRef: string) => {
    const result = await homologarIntegracao(configId, evidenciaRef);
    setIntegracoes((prev) =>
      prev.map((i) =>
        i.configuracao?.configuracao_id === configId ? { ...i, configuracao: result } : i
      )
    );
  }, []);

  return (
    <div className="mx-auto w-full max-w-5xl space-y-5">
      <div className="space-y-1">
        <h1 className="text-2xl font-bold">Integrações e Credenciais</h1>
        <p className="text-muted-foreground">
          Configure as credenciais e contas que pertencem ao seu estabelecimento. Cada configuração é isolada pelo tenant e pela unidade autenticados.
        </p>
      </div>

      <Card className="border-blue-400/20 bg-blue-500/[0.06]">
        <CardContent className="space-y-3 p-4">
          <div>
            <CardTitle className="text-base font-semibold">Serviços fornecidos pela Kordena</CardTitle>
            <p className="mt-1 text-sm text-muted-foreground">
              Google Gemini e Google Maps são serviços de plataforma administrados pela FM Tecnologia. O estabelecimento usa essas capacidades sem cadastrar chaves próprias nesta área.
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Badge variant="secondary">Google Gemini · gerenciado pela plataforma</Badge>
            <Badge variant="secondary">Google Maps · gerenciado pela plataforma</Badge>
          </div>
        </CardContent>
      </Card>

      <div className="space-y-1">
        <h2 className="text-lg font-semibold">Credenciais do estabelecimento</h2>
        <p className="text-sm text-muted-foreground">
          Mercado Pago, PagBank, Meta/WhatsApp, marketplaces, fiscal e demais contas do negócio são configurados pelo Proprietário/Administrador.
        </p>
      </div>

      {error && (
        <div className="p-4 rounded-lg border bg-red-50 text-red-800 dark:bg-red-900/20 border-red-200">
          <p>{error}</p>
        </div>
      )}

      {!loading && (
        <div className="flex flex-wrap gap-2" role="group" aria-label="Categorias de integrações">
          {([
            ['pagamentos', 'Meios de pagamento'],
            ['bancos', 'Contas bancárias'],
            ['outros', 'Outras integrações'],
          ] as const).map(([valor, titulo]) => (
            <Button
              type="button"
              key={valor}
              size="sm"
              variant={grupoAtivo === valor ? 'default' : 'outline'}
              onClick={() => setGrupoAtivo(valor)}
            >
              {titulo}
            </Button>
          ))}
        </div>
      )}

      {loading ? (
        <div className="flex justify-center py-12">
          <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-primary" />
        </div>
      ) : (
        <div className="grid gap-3">
          {integracoes.filter((integracao) => {
            const service = integracao.catalogo.servico;
            if (grupoAtivo === 'pagamentos') return service.startsWith('pagamentos.');
            if (grupoAtivo === 'bancos') return service === 'financeiro.conta_bancaria';
            return !service.startsWith('pagamentos.') && service !== 'financeiro.conta_bancaria';
          }).map((integracao) => (
            <Card
              key={integracao.catalogo.servico + '--' + integracao.catalogo.provedor}
              className="overflow-hidden"
            >
              <CardContent className="p-4">
                <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <CardTitle className="text-base font-semibold">
                        {integracao.catalogo.label}
                      </CardTitle>
                      {integracao.catalogo.runtime_operacional === false && (
                        <Badge variant="outline" className="text-[11px]">Apenas cadastro</Badge>
                      )}
                      {integracao.configuracao ? (
                        <Badge
                          className={
                            PRONTIDAO_COLORS[integracao.configuracao.prontidao.estado] +
                            ' text-[11px]'
                          }
                        >
                          {PRONTIDAO_LABELS[integracao.configuracao.prontidao.estado]}
                        </Badge>
                      ) : (
                        <Badge variant="secondary" className="text-[11px]">
                          Não configurada
                        </Badge>
                      )}
                    </div>

                    {integracao.configuracao && (
                      <div className="mt-1.5 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                        <span>{AMBIENTE_LABELS[integracao.configuracao.ambiente]}</span>
                        <span aria-hidden="true">•</span>
                        <span>
                          {integracao.configuracao.habilitada ? 'Habilitada' : 'Desabilitada'}
                        </span>
                        {integracao.configuracao.homologada && (
                          <>
                            <span aria-hidden="true">•</span>
                            <span>Homologada</span>
                          </>
                        )}
                      </div>
                    )}
                  </div>

                  <Dialog>
                    <DialogTrigger asChild>
                      <Button
                        variant="outline"
                        size="sm"
                        className="h-9 shrink-0 px-4 sm:min-w-28"
                      >
                        {integracao.configuracao ? 'Ver / Editar' : 'Configurar'}
                      </Button>
                    </DialogTrigger>
                    <IntegracaoDetailDialog
                      integracao={integracao}
                      onSave={handleSave}
                      onHealthcheck={handleHealthcheck}
                      onHomologar={handleHomologar}
                    />
                  </Dialog>
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      )}
    </div>
  );
}