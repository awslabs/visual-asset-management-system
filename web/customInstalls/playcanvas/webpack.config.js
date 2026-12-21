const path = require("path");
const webpack = require("webpack");

module.exports = {
    mode: "production",
    entry: "./src/index.js",
    output: {
        path: path.resolve(__dirname, "dist"),
        filename: "playcanvas.bundle.js",
        library: "pc",
        libraryTarget: "umd",
        globalObject: "this",
    },
    resolve: {
        extensions: [".js", ".ts"],
    },
    plugins: [
        // webpack replaces `import.meta.url` with the file URL of the source module at build time, which
        // embeds the build machine's user name and home path in the bundle (#1165). The engine reads it
        // only as the last-resort base URL of a script module load outside a browser and outside Node.
        new webpack.DefinePlugin({ "import.meta.url": JSON.stringify("about:blank") }),
    ],
    optimization: {
        minimize: true,
    },
};
