package main

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strconv"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/config"
	"github.com/aws/aws-sdk-go-v2/feature/dynamodb/attributevalue"
	"github.com/aws/aws-sdk-go-v2/service/dynamodb"
	"github.com/aws/aws-sdk-go-v2/service/dynamodb/types"
	_ "github.com/mattn/go-sqlite3"
)

func openStore(ctx context.Context) (orderStore, error) {
	backend := os.Getenv("DB_BACKEND")
	switch backend {
	case "", "sqlite":
		return openSQLite()
	case "dynamodb":
		table := os.Getenv("DYNAMODB_TABLE")
		if table == "" {
			return nil, errors.New("DYNAMODB_TABLE is required")
		}
		configuration, err := config.LoadDefaultConfig(ctx)
		if err != nil {
			return nil, err
		}
		return &dynamoOrders{client: dynamodb.NewFromConfig(configuration), table: aws.String(table)}, nil
	default:
		return nil, fmt.Errorf("unsupported DB_BACKEND: %q", backend)
	}
}

const fields = "id, customer, description, status, created_at"

type sqliteOrders struct{ db *sql.DB }

func openSQLite() (*sqliteOrders, error) {
	path := os.Getenv("DB_PATH")
	if path == "" {
		path = "orders.db"
	}
	if err := os.MkdirAll(filepath.Dir(path), 0755); err != nil {
		return nil, err
	}
	db, err := sql.Open("sqlite3", path+"?_busy_timeout=5000")
	if err != nil {
		return nil, err
	}
	db.SetMaxOpenConns(1)
	_, err = db.Exec(`CREATE TABLE IF NOT EXISTS orders (
		id INTEGER PRIMARY KEY AUTOINCREMENT,
		customer TEXT NOT NULL,
		description TEXT NOT NULL,
		status TEXT NOT NULL CHECK (status IN ('pending', 'processing', 'shipped', 'cancelled')),
		created_at TEXT NOT NULL
	)`)
	if err != nil {
		db.Close()
		return nil, err
	}
	return &sqliteOrders{db: db}, nil
}

func scan(row interface{ Scan(...any) error }) (order, error) {
	var item order
	err := row.Scan(&item.ID, &item.Customer, &item.Description, &item.Status, &item.CreatedAt)
	return item, err
}

func (s *sqliteOrders) health(ctx context.Context) error {
	return s.db.PingContext(ctx)
}

func (s *sqliteOrders) list(ctx context.Context) ([]order, error) {
	rows, err := s.db.QueryContext(ctx, "SELECT "+fields+" FROM orders ORDER BY id")
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	items := []order{}
	for rows.Next() {
		item, err := scan(rows)
		if err != nil {
			return nil, err
		}
		items = append(items, item)
	}
	return items, rows.Err()
}

func (s *sqliteOrders) create(ctx context.Context, item order) (order, error) {
	return scan(s.db.QueryRowContext(ctx, `INSERT INTO orders
		(customer, description, status, created_at) VALUES (?, ?, ?, ?) RETURNING `+fields,
		item.Customer, item.Description, item.Status, item.CreatedAt))
}

func (s *sqliteOrders) get(ctx context.Context, id int64) (order, error) {
	return scan(s.db.QueryRowContext(ctx, "SELECT "+fields+" FROM orders WHERE id = ?", id))
}

func (s *sqliteOrders) update(ctx context.Context, id int64, status string) (order, error) {
	return scan(s.db.QueryRowContext(ctx, "UPDATE orders SET status = ? WHERE id = ? RETURNING "+fields, status, id))
}

func (s *sqliteOrders) delete(ctx context.Context, id int64) error {
	return s.db.QueryRowContext(ctx, "DELETE FROM orders WHERE id = ? RETURNING id", id).Scan(&id)
}

type dynamoOrders struct {
	client *dynamodb.Client
	table  *string
}

type dynamoOrder struct {
	Key         string `dynamodbav:"id"`
	ID          int64  `dynamodbav:"order_id"`
	Customer    string `dynamodbav:"customer"`
	Description string `dynamodbav:"description"`
	Status      string `dynamodbav:"status"`
	CreatedAt   string `dynamodbav:"created_at"`
}

func readOrder(fields map[string]types.AttributeValue) (order, error) {
	if len(fields) == 0 {
		return order{}, sql.ErrNoRows
	}
	var stored dynamoOrder
	if err := attributevalue.UnmarshalMap(fields, &stored); err != nil {
		return order{}, err
	}
	return order{ID: stored.ID, Customer: stored.Customer, Description: stored.Description,
		Status: stored.Status, CreatedAt: stored.CreatedAt}, nil
}

func orderKey(id int64) map[string]types.AttributeValue {
	return map[string]types.AttributeValue{"id": &types.AttributeValueMemberS{Value: "order#" + strconv.FormatInt(id, 10)}}
}

func (s *dynamoOrders) health(ctx context.Context) error {
	_, err := s.client.DescribeTable(ctx, &dynamodb.DescribeTableInput{TableName: s.table})
	return err
}

func (s *dynamoOrders) list(ctx context.Context) ([]order, error) {
	pages := dynamodb.NewScanPaginator(s.client, &dynamodb.ScanInput{
		TableName: s.table, ConsistentRead: aws.Bool(true), FilterExpression: aws.String("begins_with(id, :prefix)"),
		ExpressionAttributeValues: map[string]types.AttributeValue{":prefix": &types.AttributeValueMemberS{Value: "order#"}},
	})
	items := []order{}
	for pages.HasMorePages() {
		page, err := pages.NextPage(ctx)
		if err != nil {
			return nil, err
		}
		for _, row := range page.Items {
			item, err := readOrder(row)
			if err != nil {
				return nil, err
			}
			items = append(items, item)
		}
	}
	sort.Slice(items, func(i, j int) bool { return items[i].ID < items[j].ID })
	return items, nil
}

func (s *dynamoOrders) create(ctx context.Context, item order) (order, error) {
	counter, err := s.client.UpdateItem(ctx, &dynamodb.UpdateItemInput{
		TableName: s.table, Key: map[string]types.AttributeValue{"id": &types.AttributeValueMemberS{Value: "counter#orders"}},
		UpdateExpression: aws.String("ADD #counter :one"), ExpressionAttributeNames: map[string]string{"#counter": "value"},
		ExpressionAttributeValues: map[string]types.AttributeValue{":one": &types.AttributeValueMemberN{Value: "1"}},
		ReturnValues:              types.ReturnValueUpdatedNew,
	})
	if err != nil {
		return order{}, err
	}
	value, ok := counter.Attributes["value"].(*types.AttributeValueMemberN)
	if !ok {
		return order{}, errors.New("missing order ID counter")
	}
	item.ID, err = strconv.ParseInt(value.Value, 10, 64)
	if err != nil {
		return order{}, err
	}
	record, err := attributevalue.MarshalMap(dynamoOrder{
		Key: "order#" + value.Value, ID: item.ID, Customer: item.Customer, Description: item.Description,
		Status: item.Status, CreatedAt: item.CreatedAt,
	})
	if err != nil {
		return order{}, err
	}
	_, err = s.client.PutItem(ctx, &dynamodb.PutItemInput{
		TableName: s.table, Item: record, ConditionExpression: aws.String("attribute_not_exists(id)"),
	})
	return item, err
}

func (s *dynamoOrders) get(ctx context.Context, id int64) (order, error) {
	result, err := s.client.GetItem(ctx, &dynamodb.GetItemInput{
		TableName: s.table, Key: orderKey(id), ConsistentRead: aws.Bool(true),
	})
	if err != nil {
		return order{}, err
	}
	return readOrder(result.Item)
}

func (s *dynamoOrders) update(ctx context.Context, id int64, status string) (order, error) {
	result, err := s.client.UpdateItem(ctx, &dynamodb.UpdateItemInput{
		TableName: s.table, Key: orderKey(id), ConditionExpression: aws.String("attribute_exists(id)"),
		UpdateExpression: aws.String("SET #status = :status"), ExpressionAttributeNames: map[string]string{"#status": "status"},
		ExpressionAttributeValues: map[string]types.AttributeValue{":status": &types.AttributeValueMemberS{Value: status}},
		ReturnValues:              types.ReturnValueAllNew,
	})
	var condition *types.ConditionalCheckFailedException
	if errors.As(err, &condition) {
		return order{}, sql.ErrNoRows
	}
	if err != nil {
		return order{}, err
	}
	return readOrder(result.Attributes)
}

func (s *dynamoOrders) delete(ctx context.Context, id int64) error {
	result, err := s.client.DeleteItem(ctx, &dynamodb.DeleteItemInput{
		TableName: s.table, Key: orderKey(id), ReturnValues: types.ReturnValueAllOld,
	})
	if err == nil && len(result.Attributes) == 0 {
		return sql.ErrNoRows
	}
	return err
}
