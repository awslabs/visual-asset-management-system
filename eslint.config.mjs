import js from "@eslint/js";
import globals from "globals";
import tseslint from "typescript-eslint";
import react from "eslint-plugin-react";
import reactHooks from "eslint-plugin-react-hooks";

export default tseslint.config(
    { ignores: ["**/node_modules/**", "**/dist/**", "**/cdk.out*/**", "**/build/**"] },
    js.configs.recommended,
    tseslint.configs.recommended,
    {
        languageOptions: {
            ecmaVersion: "latest",
            sourceType: "module",
            globals: { ...globals.browser, ...globals.node, ...globals.es2021 },
        },
    },
    {
        rules: {
            "@typescript-eslint/no-explicit-any": "warn",
            "@typescript-eslint/no-require-imports": "warn",
            "@typescript-eslint/no-unused-vars": "warn",
            "preserve-caught-error": "warn",
            "no-useless-assignment": "warn",
        },
    },
    {
        files: ["web/src/**/*.{js,jsx,ts,tsx,cjs}"],
        extends: [react.configs.flat.recommended],
        plugins: { "react-hooks": reactHooks },
        languageOptions: {
            parserOptions: { ecmaFeatures: { jsx: true } },
            globals: { ...globals.browser, ...globals.jest },
        },
        settings: { react: { version: "detect" } },
        rules: {
            "react-hooks/rules-of-hooks": "error",
            "react-hooks/exhaustive-deps": "warn",
            "react/react-in-jsx-scope": "off",
            "react/prop-types": "off",
            "@typescript-eslint/no-explicit-any": "off",
            "@typescript-eslint/no-empty-function": "warn",
            "@typescript-eslint/no-empty-object-type": "warn",
            "@typescript-eslint/no-unsafe-function-type": "warn",
            "@typescript-eslint/no-wrapper-object-types": "warn",
            "@typescript-eslint/ban-ts-comment": "warn",
            "@typescript-eslint/no-require-imports": "warn",
            "@typescript-eslint/no-non-null-asserted-optional-chain": "warn",
            "no-prototype-builtins": "warn",
            "no-case-declarations": "warn",
            "no-empty": "warn",
            "no-empty-pattern": "warn",
            "no-useless-escape": "warn",
            "no-constant-condition": "warn",
            "no-control-regex": "warn",
            "prefer-const": "warn",
            "react/no-unescaped-entities": "warn",
            "react/no-children-prop": "warn",
            "react/jsx-key": "warn",
            // Native dialogs are not used in the web app: show a toast, and an inline message
            // where it has context. See web/CLAUDE.md section 6.5.
            "no-alert": "error",
        },
    },
    {
        files: ["web/src/__mocks__/**/*.js"],
        languageOptions: { globals: globals.commonjs },
    }
);
