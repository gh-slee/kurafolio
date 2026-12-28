import type { Locale } from "../lib/api";
import { useI18n } from "../lib/i18n";

export function Language({
  onChange,
}: {
  onChange?: (locale: Locale) => void;
}) {
  const { locale, setLocale, t } = useI18n();
  return (
    <label>
      {t("language")}
      <select
        value={locale}
        onChange={(event) => {
          const value = event.target.value as Locale;
          setLocale(value);
          onChange?.(value);
        }}
      >
        <option value="en-CA">English</option>
        <option value="zh-TW">繁體中文</option>
        <option value="zh-CN">简体中文</option>
      </select>
    </label>
  );
}
