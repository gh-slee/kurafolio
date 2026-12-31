import { useI18n } from "../lib/i18n";
import type { Me } from "./api";
import "./imports.css";

export function ImportPage({ me }: { me: Me }) {
  const { t } = useI18n();
  return (
    <div className="v2-imports" data-user={me.user.id}>
      <p className="v2-imports-notice">{t("app011j.notice")}</p>
    </div>
  );
}
