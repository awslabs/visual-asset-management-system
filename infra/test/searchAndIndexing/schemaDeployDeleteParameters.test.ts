/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #1485: the OpenSearch schema-deploy custom resource wrote the endpoint and index-name SSM parameters
 * and did nothing on Delete, so they stayed after OpenSearch was turned off. The Delete now removes them
 * while the endpoint parameter still holds this resource's endpoint, and keeps them when another
 * deployment (a serverless/provisioned switch) has written its own.
 */

import { removeSsmParametersIfOwned } from "../../lib/nestedStacks/searchAndIndexing/constructs/schemaDeploy/deployschema";

const PROPS = {
    endpointSSMParam: "/vams/aos/endPoint",
    assetIndexNameSSMParam: "/vams/aos/assetIndexName",
    fileIndexNameSSMParam: "/vams/aos/fileIndexName",
    domainEndpoint: "https://domain.example",
};

type Command = { constructor: { name: string }; input: { Name: string } };

function fakeClient(options: {
    current?: string;
    getError?: string;
    deleteErrors?: Record<string, string>;
}) {
    const sent: Array<{ kind: string; name: string }> = [];
    return {
        sent,
        client: {
            send: jest.fn(async (command: Command) => {
                const kind = command.constructor.name;
                sent.push({ kind, name: command.input.Name });
                if (kind === "GetParameterCommand") {
                    if (options.getError)
                        throw Object.assign(new Error(options.getError), {
                            name: options.getError,
                        });
                    return { Parameter: { Value: options.current } };
                }
                const error = options.deleteErrors?.[command.input.Name];
                if (error) throw Object.assign(new Error(error), { name: error });
                return {};
            }),
        } as any,
    };
}

const deletes = (sent: Array<{ kind: string; name: string }>) =>
    sent.filter((c) => c.kind === "DeleteParameterCommand").map((c) => c.name);

jest.spyOn(console, "log").mockImplementation(() => undefined);
jest.spyOn(console, "warn").mockImplementation(() => undefined);

test("the endpoint still names this resource: the three parameters are deleted", async () => {
    const { client, sent } = fakeClient({ current: PROPS.domainEndpoint });
    await expect(removeSsmParametersIfOwned(PROPS, client)).resolves.toBe("deleted");
    expect(deletes(sent)).toEqual([
        PROPS.endpointSSMParam,
        PROPS.assetIndexNameSSMParam,
        PROPS.fileIndexNameSSMParam,
    ]);
});

test("a serverless resource compares its collection endpoint", async () => {
    const serverless = {
        ...PROPS,
        domainEndpoint: undefined,
        collectionEndpoint: "https://coll.example",
    };
    const { client, sent } = fakeClient({ current: "https://coll.example" });
    await expect(removeSsmParametersIfOwned(serverless, client)).resolves.toBe("deleted");
    expect(deletes(sent)).toHaveLength(3);
});

test("another deployment's endpoint is in the parameter: nothing is deleted", async () => {
    const { client, sent } = fakeClient({ current: "https://other.example" });
    await expect(removeSsmParametersIfOwned(PROPS, client)).resolves.toBe("kept");
    expect(deletes(sent)).toEqual([]);
});

test("an endpoint parameter that is already gone is success", async () => {
    const { client, sent } = fakeClient({ getError: "ParameterNotFound" });
    await expect(removeSsmParametersIfOwned(PROPS, client)).resolves.toBe("absent");
    expect(deletes(sent)).toEqual([]);
});

test("a parameter that disappears during the delete is not an error", async () => {
    const { client } = fakeClient({
        current: PROPS.domainEndpoint,
        deleteErrors: { [PROPS.assetIndexNameSSMParam]: "ParameterNotFound" },
    });
    await expect(removeSsmParametersIfOwned(PROPS, client)).resolves.toBe("deleted");
});

test("an SDK error is logged and reported, never thrown", async () => {
    const read = fakeClient({ getError: "AccessDeniedException" });
    await expect(removeSsmParametersIfOwned(PROPS, read.client)).resolves.toBe("error");
    const write = fakeClient({
        current: PROPS.domainEndpoint,
        deleteErrors: { [PROPS.fileIndexNameSSMParam]: "ThrottlingException" },
    });
    await expect(removeSsmParametersIfOwned(PROPS, write.client)).resolves.toBe("error");
});

test("a resource without an endpoint or a parameter name deletes nothing", async () => {
    const { client, sent } = fakeClient({ current: "x" });
    await expect(removeSsmParametersIfOwned({}, client)).resolves.toBe("skipped");
    await expect(
        removeSsmParametersIfOwned({ endpointSSMParam: PROPS.endpointSSMParam }, client)
    ).resolves.toBe("skipped");
    expect(sent).toEqual([]);
});
