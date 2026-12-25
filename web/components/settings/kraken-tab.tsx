"use client";

import { useState } from "react";
import { toast } from "sonner";
import { CheckCircle2, Loader2, PlugZap, ShieldCheck } from "lucide-react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import {
  useSettingMutation,
  useKrakenStatus,
  useKrakenTest,
  useInvestmentAccounts,
} from "@/lib/api/hooks";

/** A write-only field: what is stored is never shown again (the API does not
 *  send it back), only whether there is one. */
function SecretField({ id, label, stored, placeholder, onSave, saving }: {
  id: string; label: string; stored: boolean; placeholder: string;
  onSave: (value: string) => void; saving: boolean;
}) {
  const [value, setValue] = useState("");
  return (
    <div className="max-w-md space-y-1">
      <Label htmlFor={id}>{label}</Label>
      <div className="flex items-center gap-2">
        <Input
          id={id}
          type="password"
          autoComplete="off"
          placeholder={stored ? "•••••••• (enregistrée)" : placeholder}
          value={value}
          onChange={(e) => setValue(e.target.value)}
        />
        <Button size="sm" disabled={!value.trim() || saving} onClick={() => { onSave(value.trim()); setValue(""); }}>
          Enregistrer
        </Button>
      </div>
      {stored && (
        <p className="flex items-center gap-1 text-xs text-positive">
          <CheckCircle2 className="size-3" /> Enregistrée
        </p>
      )}
    </div>
  );
}

export function KrakenTab() {
  const { data: status } = useKrakenStatus();
  const { data: accounts = [] } = useInvestmentAccounts();
  const mutation = useSettingMutation();
  const test = useKrakenTest();
  const [verdict, setVerdict] = useState<{ ok: boolean; text: string } | null>(null);

  const save = (key: string, value: string, msg: string) =>
    mutation.mutate({ key, value }, { onSuccess: () => { toast.success(msg); setVerdict(null); } });

  const handleTest = () => {
    test.mutate(undefined, {
      onSuccess: () => setVerdict({ ok: true, text: "Connexion réussie : la clé lit vos soldes et ne peut pas retirer de fonds." }),
      onError: (e) => setVerdict({ ok: false, text: e instanceof Error ? e.message : "Échec de la connexion" }),
    });
  };

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <PlugZap className="size-4" /> Connexion Kraken (consultation des soldes)
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <p className="text-sm text-muted-foreground">
            Lit vos soldes Kraken (staking et Earn compris) et les tient à jour comme positions du compte choisi, au
            cours de Kraken en euros. Kraken ne communique pas vos prix d&apos;achat : indiquez le PRU de chaque
            position pour voir son gain.
          </p>

          <ol className="max-w-2xl list-decimal space-y-1 pl-5 text-sm text-muted-foreground">
            <li>Dans Kraken : Paramètres → API → Créer une clé API.</li>
            <li>
              Ne cochez que <span className="font-medium text-foreground">« Query Funds »</span> (consulter les fonds).
              La clé est enregistrée dans la base et dans chaque sauvegarde : une clé qui peut retirer des fonds est
              refusée. Kraken ne permet pas de vérifier les autres droits — ne cochez donc ni le trading ni les dépôts.
            </li>
            <li>Collez ci-dessous la clé API et la clé privée (Kraken n&apos;affiche la clé privée qu&apos;une fois).</li>
          </ol>

          <SecretField
            id="kraken-key" label="Clé API" stored={!!status?.has_key} placeholder="Collez la clé API"
            saving={mutation.isPending} onSave={(v) => save("kraken_api_key", v, "Clé API enregistrée")}
          />
          <SecretField
            id="kraken-secret" label="Clé privée" stored={!!status?.has_secret} placeholder="Collez la clé privée"
            saving={mutation.isPending} onSave={(v) => save("kraken_api_secret", v, "Clé privée enregistrée")}
          />

          <div className="max-w-md space-y-1">
            <Label>Compte d&apos;investissement qui reçoit les positions</Label>
            <Select
              value={status?.account_id != null ? String(status.account_id) : undefined}
              onValueChange={(v) => save("kraken_account_id", v, "Compte mis à jour")}
            >
              <SelectTrigger>
                <SelectValue placeholder="Choisir un compte…" />
              </SelectTrigger>
              <SelectContent>
                {accounts.map((a) => (
                  <SelectItem key={a.id} value={String(a.id)}>
                    {a.name} {a.bank_name ? `· ${a.bank_name}` : ""}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <p className="text-xs text-muted-foreground">
              Une position par crypto ; les euros (ou dollars…) présents sur Kraken deviennent des liquidités. Une fois synchronisé, le
              compte est valorisé par ses positions, plus par ses relevés manuels.
            </p>
          </div>

          <div className="flex max-w-md items-center justify-between rounded-lg border border-border px-3 py-2.5">
            <div>
              <p className="text-sm font-medium">Synchroniser au démarrage</p>
              <p className="text-xs text-muted-foreground">Met les quantités à jour à chaque lancement de l&apos;application.</p>
            </div>
            <Switch
              checked={!!status?.auto_sync}
              onCheckedChange={(v) => save("kraken_auto_sync", v ? "true" : "false", v ? "Synchronisation au démarrage activée" : "Synchronisation au démarrage désactivée")}
            />
          </div>

          <div className="space-y-2 pt-1">
            <div className="flex flex-wrap items-center gap-3">
              <Button variant="outline" size="sm" disabled={!status?.has_key || !status?.has_secret || test.isPending} onClick={handleTest}>
                {test.isPending ? <Loader2 className="mr-1.5 size-3.5 animate-spin" /> : <ShieldCheck className="mr-1.5 size-3.5" />}
                Tester la connexion
              </Button>
              {status?.last_status && (
                <span className="text-xs text-muted-foreground">
                  Dernière synchro : {status.last_sync ? new Date(status.last_sync + "Z").toLocaleString("fr-FR") : "—"} · {status.last_status}
                </span>
              )}
            </div>
            {verdict && (
              <p role="status" className={verdict.ok ? "text-sm text-positive" : "max-w-2xl text-sm text-negative"}>
                {verdict.text}
              </p>
            )}
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
