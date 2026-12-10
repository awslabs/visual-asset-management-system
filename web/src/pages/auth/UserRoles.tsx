/*
 * Copyright 2022 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import ListDefinition from "../../components/list/list-definitions/types/ListDefinition";
import ColumnDefinition from "../../components/list/list-definitions/types/ColumnDefinition";
import ListPageNoDatabase from "../ListPageNoDatabase";
import { fetchUserRoles, deleteUserRole } from "../../services/APIService";
import CreateUserRole from "./CreateUserRole";
import { useState } from "react";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import { routeDisabledReason } from "../../features/orchestration/permissions/routeDisabledReason";

/** The API route the page's Create, Edit and Delete Selected buttons call, each with its own method. */
export const USER_ROLES_API_ROUTE = "/user-roles";

const userRoleBody = {
    userId: "",
};

export const UserRolesListDefinition = new ListDefinition({
    pluralName: "Users in Roles",
    pluralNameTitleCase: "Users in Roles",
    singularNameTitleCase: "Users in Role",
    visibleColumns: ["userId", "roleName"],
    filterColumns: [{ name: "name", placeholder: "Name" }],
    elementId: "userId",
    deleteFunction: async (item: any): Promise<[boolean, string, string]> => {
        userRoleBody.userId = item.userId;
        try {
            const result: any = await deleteUserRole(userRoleBody);
            return [result[0], result[1] || "", ""];
        } catch (error: any) {
            console.log(error);
            return [false, error?.message || "Failed to delete user role", error?.message];
        }
    },
    columnDefinitions: [
        new ColumnDefinition({
            id: "userId",
            header: "User ID",
            cellWrapper: (props: any) => {
                return <>{props.children}</>;
            },
            sortingField: "userId",
        }),
        new ColumnDefinition({
            id: "roleName",
            header: "Roles",
            cellWrapper: (props: any) => {
                return <>{props.children}</>;
            },
            sortingField: "roleName",
        }),
    ],
});

export default function UserRoles() {
    const [reloadKey, setReloadKey] = useState(0);

    const reloadChild = () => {
        setReloadKey(reloadKey - 1);
    };

    // Each button is offered only when the role may call its own route (POST, PUT, DELETE).
    const { loading: permissionsLoading, failed: permissionsFailed, can } = useAllowedRoutes();
    const createDisabledReason = routeDisabledReason(
        permissionsLoading,
        permissionsFailed,
        can("POST", USER_ROLES_API_ROUTE),
        "Your role does not allow adding users to roles."
    );
    const canEdit = can("PUT", USER_ROLES_API_ROUTE);
    const canDelete = can("DELETE", USER_ROLES_API_ROUTE);
    return (
        <>
            <ListPageNoDatabase
                singularName={"Users in Role"}
                singularNameTitleCase={"Users in Role"}
                pluralName={"Users in Roles"}
                pluralNameTitleCase={"Users in Roles"}
                listDefinition={UserRolesListDefinition}
                CreateNewElement={CreateUserRole}
                createDisabledReason={createDisabledReason}
                editEnabled={canEdit}
                hideDeleteButton={!canDelete}
                fetchElements={fetchUserRoles}
                fetchAllElements={fetchUserRoles}
                onReload={reloadChild}
            />
        </>
    );
}
