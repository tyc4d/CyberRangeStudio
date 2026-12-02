import { useAuth } from "../lib/auth";
import { Empty, PageHead } from "../components/ui";
import { useT } from "../i18n";

// Placeholder. Lab status, connection details and the flag box come in a later workstream.
export function StudentPage() {
  const t = useT();
  const { user } = useAuth();
  return (
    <div className="page">
      <PageHead title={t("student.title")} desc={t("student.welcome", { name: user?.username ?? "" })} />
      <Empty>
        <strong>{t("student.labPending")}</strong>
        <div>{t("student.labPendingBody")}</div>
      </Empty>
    </div>
  );
}
