const hostEditFields = new Set(["task_id", "workspace_id", "member_id", "user_id", "raw_command", "assistant_turn_id",
  "request_id", "knowledge_page", "expected_timeline_version_id", "expected_timeline_sequence"]);
export function modelParameters(apiSchema: any) {
  const schema = structuredClone(apiSchema);
  for (const field of hostEditFields) delete schema.properties[field];
  schema.required = (schema.required || []).filter((field: string) => !hostEditFields.has(field));
  schema.additionalProperties = false;
  return schema;
}

function compactField(field: any, definitions: Record<string, any>): any {
  if (field.$ref) {
    const source = definitions[field.$ref.split("/").at(-1)];
    if (!source || source.type === "object") return {type: "object", properties: {}, additionalProperties: true};
    return compactField(source, definitions);
  }
  const choices = field.anyOf ?? field.oneOf;
  if (choices) {
    const alternatives = choices.map((choice: any) => compactField(choice, definitions));
    const unique = [...new Map(alternatives.map((choice: any) => [JSON.stringify(choice), choice])).values()];
    return unique.length === 1 ? unique[0] : {anyOf: unique};
  }
  const {title, default: _default, description, ...constraints} = field;
  if (constraints.items && typeof constraints.items === "object") constraints.items = compactField(constraints.items, definitions);
  if (constraints.prefixItems) constraints.prefixItems = constraints.prefixItems.map((item: any) => compactField(item, definitions));
  if (constraints.properties) constraints.properties = Object.fromEntries(Object.entries(constraints.properties)
    .map(([key, property]) => [key, compactField(property, definitions)]));
  if (constraints.allOf) constraints.allOf = constraints.allOf.map((choice: any) => compactField(choice, definitions));
  return constraints;
}

export function typedEditSchema(capabilities: any) {
  const {properties, required, $defs} = capabilities.schema;
  const fields = Object.fromEntries(Object.entries(properties).filter(([name]) => !isHostEditField(name))
    .map(([name, field]) => [name, compactField(field, $defs ?? {})]));
  fields.operation_type = {...fields.operation_type, enum: capabilities.supported_operations};
  return {type: "object", properties: fields, required: (required || []).filter((name: string) => !isHostEditField(name)),
    additionalProperties: false};
}

export function operationEditCapabilities(capabilities: any, operationType: string) {
  const operation = capabilities.operations?.find((item: any) => item.operation_type === operationType);
  if (!operation) throw new Error("当前作品没有这项编辑操作，请查看可用的操作。");
  const direct = capabilities.direct_apply?.operations.find((item: any) => item.operation_type === operationType);
  const fields = new Set(["operation_type", ...operation.parameter_fields]);
  const schema = modelParameters(capabilities.schema);
  schema.properties = Object.fromEntries(Object.entries(schema.properties).filter(([key]) => fields.has(key)));
  schema.properties.operation_type = {type: "string", enum: [operationType]};
  schema.required = ["operation_type", ...operation.required_fields];
  const definitions: Record<string, unknown> = {};
  const collectReferences = (value: any) => {
    if (!value || typeof value !== "object") return;
    if (typeof value.$ref === "string" && value.$ref.startsWith("#/$defs/")) {
      const name = value.$ref.slice(8);
      if (!Object.hasOwn(definitions, name) && schema.$defs?.[name]) {
        definitions[name] = schema.$defs[name];
        collectReferences(definitions[name]);
      }
    }
    Object.values(value).forEach(collectReferences);
  };
  collectReferences(schema.properties);
  delete schema.$defs;
  if (Object.keys(definitions).length) schema.$defs = definitions;
  const units = Object.fromEntries(Object.entries(capabilities.units ?? {}).filter(([key]) => fields.has(key.split(".")[0])));
  return {task_id: capabilities.task_id, timeline_version_id: capabilities.timeline_version_id,
    timeline_sequence: capabilities.timeline_sequence, operation, direct_apply: direct,
    ...(operationType === "EditAudioTimeline" ? {audio_actions: capabilities.audio_actions} : {}), schema, units};
}

export const isHostEditField = (field: string) => hostEditFields.has(field);
