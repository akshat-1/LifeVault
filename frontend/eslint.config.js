import js from "@eslint/js";
import reactHooks from "eslint-plugin-react-hooks";
import globals from "globals";
import tseslint from "typescript-eslint";

const storageBan = "Decrypted vault data must stay in memory: browser storage is banned.";

export default tseslint.config(
  { ignores: ["dist", "playwright-report", "test-results"] },
  {
    files: ["**/*.{ts,tsx}"],
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    languageOptions: { ecmaVersion: 2022, globals: globals.browser },
    plugins: { "react-hooks": reactHooks },
    rules: {
      ...reactHooks.configs.recommended.rules,
      "no-restricted-globals": [
        "error",
        { name: "localStorage", message: storageBan },
        { name: "sessionStorage", message: storageBan },
        { name: "indexedDB", message: storageBan },
      ],
      "no-restricted-properties": [
        "error",
        { object: "window", property: "localStorage", message: storageBan },
        { object: "window", property: "sessionStorage", message: storageBan },
        { object: "window", property: "indexedDB", message: storageBan },
        { object: "document", property: "cookie", message: storageBan },
      ],
    },
  },
  {
    files: ["e2e/**/*.ts", "playwright.config.ts"],
    rules: { "no-restricted-globals": "off", "no-restricted-properties": "off" },
  },
);
