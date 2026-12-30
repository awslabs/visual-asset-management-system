/*
 * Copyright 2022 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */
import PropTypes from "prop-types";

interface ColumnDefinitionType {
    id: any;
    header: any;
    CellWrapper: any;
    sortingField: any;
    value?: (item: any) => any;
}

interface ColumnDefinitionConstructor {
    new (props: any): ColumnDefinitionType;
    (props: any): void;
    propTypes: any;
}

// `value` is for a column whose value is computed from the row rather than read from its field
// `id`: the table's cell, text filter and sorting read it instead of `item[id]`.
const ColumnDefinition = function (this: any, props: any) {
    const { id, header, cellWrapper, sortingField, value } = props;
    this.id = id;
    this.header = header;
    this.CellWrapper = cellWrapper;
    this.sortingField = sortingField;
    if (typeof value === "function") this.value = value;
} as unknown as ColumnDefinitionConstructor;

export default ColumnDefinition;

ColumnDefinition.propTypes = {
    id: PropTypes.string.isRequired,
    header: PropTypes.string.isRequired,
    CellWrapper: PropTypes.element.isRequired,
    sortingField: PropTypes.string,
    value: PropTypes.func,
};
